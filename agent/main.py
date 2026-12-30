"""
Second Brain Agent - AG-UI endpoint using Pydantic AI.

This creates an AG-UI compatible endpoint that CopilotKit can connect to
for bidirectional state synchronization and streaming agent responses.
"""

import os
import re
import json
from contextlib import asynccontextmanager
from dotenv import load_dotenv

# Load environment variables first
load_dotenv()

from starlette.routing import Route
from starlette.responses import JSONResponse, StreamingResponse
from starlette.applications import Starlette
from starlette.requests import Request

from agent import agent, DashboardState, run_direct_pipeline
from pydantic_ai.ag_ui import StateDeps
from logger import logger, reset_log_file
from section_orchestrator import MAX_INPUT_CHARS
from section_api import plan_response, section_response
from short_api import short_response
from codex_backend import refuse_codex_when_deployed, resolved_backend

# Configuration
BACKEND_PORT = int(os.getenv("BACKEND_PORT", "8000"))
API_KEY = os.getenv("API_KEY", "")
# Reason: a deployed service without a key would be open to the internet - refuse to start.
# Markers: Railway=RAILWAY_ENVIRONMENT, Cloud Run=K_SERVICE, Modal=MODAL_IS_REMOTE ("1" in
# Function containers) / MODAL_TASK_ID (every container) - modal.com/docs/guide/environment_variables
_DEPLOY_ENV_MARKERS = ("RAILWAY_ENVIRONMENT", "K_SERVICE", "MODAL_IS_REMOTE", "MODAL_TASK_ID")


def require_api_key_when_deployed(api_key: str) -> None:
    """Raise RuntimeError if running on a known host (Railway/Cloud Run/Modal) without an API key."""
    marker = next((m for m in _DEPLOY_ENV_MARKERS if os.getenv(m)), None)
    if marker and not api_key:
        raise RuntimeError(f"API_KEY must be set when deployed ({marker} is set)")


require_api_key_when_deployed(API_KEY)
logger.info(f"[llm] resolved backend: {resolved_backend()}")
print(f"[llm] resolved backend: {resolved_backend()}", flush=True)
refuse_codex_when_deployed()  # LLM_BACKEND=codex is local-only: fail at startup on Modal/Railway/Cloud Run


def verify_api_key(request: Request) -> JSONResponse | None:
    """Return a 401 response if API_KEY is set and the request doesn't match. None if OK."""
    if not API_KEY:
        return None  # No key configured — skip auth (local dev)
    token = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    if token != API_KEY:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)


def pascal_to_screaming_snake(name: str) -> str:
    """Convert PascalCase to SCREAMING_SNAKE_CASE."""
    # Insert underscore before uppercase letters (except first)
    result = re.sub(r'(?<!^)(?=[A-Z])', '_', name)
    return result.upper()


# Map of PascalCase to SCREAMING_SNAKE_CASE event types
EVENT_TYPE_MAP = {
    "RunStarted": "RUN_STARTED",
    "RunFinished": "RUN_FINISHED",
    "RunError": "RUN_ERROR",
    "StepStarted": "STEP_STARTED",
    "StepFinished": "STEP_FINISHED",
    "StateSnapshot": "STATE_SNAPSHOT",
    "StateDelta": "STATE_DELTA",
    "MessagesSnapshot": "MESSAGES_SNAPSHOT",
    "TextMessageStart": "TEXT_MESSAGE_START",
    "TextMessageContent": "TEXT_MESSAGE_CONTENT",
    "TextMessageEnd": "TEXT_MESSAGE_END",
    "TextMessageChunk": "TEXT_MESSAGE_CHUNK",
    "ToolCallStart": "TOOL_CALL_START",
    "ToolCallArgs": "TOOL_CALL_ARGS",
    "ToolCallEnd": "TOOL_CALL_END",
    "ToolCallChunk": "TOOL_CALL_CHUNK",
    "ToolCallResult": "TOOL_CALL_RESULT",
    "Raw": "RAW",
    "Custom": "CUSTOM",
}


def transform_event_type(event_data: str) -> str:
    """Transform event type in SSE data from PascalCase to SCREAMING_SNAKE_CASE."""
    try:
        data = json.loads(event_data)
        if "type" in data:
            original_type = data["type"]
            # Check if we have a mapping, otherwise convert dynamically
            if original_type in EVENT_TYPE_MAP:
                data["type"] = EVENT_TYPE_MAP[original_type]
            elif not original_type.isupper():
                # Dynamically convert if not already SCREAMING_SNAKE_CASE
                data["type"] = pascal_to_screaming_snake(original_type)
        return json.dumps(data)
    except json.JSONDecodeError:
        return event_data


async def transform_sse_stream(original_response):
    """Transform SSE stream to use SCREAMING_SNAKE_CASE event types."""
    try:
        async for chunk in original_response.body_iterator:
            try:
                if isinstance(chunk, bytes):
                    chunk = chunk.decode('utf-8')

                # Process each line in the chunk
                lines = chunk.split('\n')
                transformed_lines = []

                for line in lines:
                    if line.startswith('event: '):
                        # Transform event name
                        event_name = line[7:]
                        if event_name in EVENT_TYPE_MAP:
                            transformed_lines.append(f'event: {EVENT_TYPE_MAP[event_name]}')
                        elif not event_name.isupper():
                            transformed_lines.append(f'event: {pascal_to_screaming_snake(event_name)}')
                        else:
                            transformed_lines.append(line)
                    elif line.startswith('data: '):
                        # Transform data JSON
                        data = line[6:]
                        transformed_data = transform_event_type(data)
                        transformed_lines.append(f'data: {transformed_data}')
                    else:
                        transformed_lines.append(line)

                yield '\n'.join(transformed_lines)
            except Exception as chunk_error:
                print(f"[SSE ERROR] Error processing chunk: {chunk_error}", flush=True)
                import traceback
                traceback.print_exc()
                raise
    except Exception as stream_error:
        print(f"[SSE ERROR] Stream error: {stream_error}", flush=True)
        import traceback
        traceback.print_exc()
        raise


# Create the base AG-UI app using Pydantic AI's built-in integration
_base_ag_ui_app = agent.to_ag_ui(
    deps=StateDeps(DashboardState()),
)

@asynccontextmanager
async def lifespan(app):
    """Lifespan context manager — replaces deprecated @app.on_event('startup')."""
    log_path = reset_log_file()
    if log_path:
        logger.info(f"Logging to stdout + file: {log_path}")
    else:
        logger.info("Logging to stdout only")
    # Reflect the actual bound port (the host injects $PORT, e.g. Railway).
    port = os.getenv("PORT", str(BACKEND_PORT))
    logger.info(f"Second Brain Agent (AG-UI) starting on port {port}")
    logger.info(f"AG-UI endpoint: POST http://localhost:{port}/")
    logger.info(f"Sync endpoint: POST http://localhost:{port}/api/generate")
    logger.info(f"Info endpoint: GET http://localhost:{port}/info")
    logger.info(f"Health endpoint: GET http://localhost:{port}/health")

    api_key = os.getenv("OPENROUTER_API_KEY")
    if not api_key:
        logger.warning("OPENROUTER_API_KEY not set")
    else:
        logger.info("OpenRouter API key configured")

    yield


# Create our wrapper app
app = Starlette(lifespan=lifespan)

# AG-UI POST endpoint with event type transformation
async def ag_ui_endpoint(request: Request):
    """
    AG-UI endpoint that wraps Pydantic AI's implementation
    and transforms event types to SCREAMING_SNAKE_CASE format.
    """
    if err := verify_api_key(request):
        return err
    try:
        # Log incoming request
        body = await request.body()
        print(f"[AG-UI] Received request: {len(body)} bytes", flush=True)

        # Create a new request with the body for the base app
        from starlette.requests import Request as StarletteRequest
        from starlette.datastructures import Headers

        # We need to recreate the request because we consumed the body
        scope = dict(request.scope)

        async def receive():
            return {"type": "http.request", "body": body}

        new_request = StarletteRequest(scope, receive)

        # Get the original response from the base AG-UI app
        # Find the POST route handler
        for route in _base_ag_ui_app.routes:
            if hasattr(route, 'methods') and 'POST' in route.methods:
                original_response = await route.endpoint(new_request)
                break
        else:
            return JSONResponse({"error": "AG-UI endpoint not found"}, status_code=500)

        # If it's a streaming response, wrap it with our transformer
        if isinstance(original_response, StreamingResponse):
            return StreamingResponse(
                transform_sse_stream(original_response),
                media_type="text/event-stream",
                headers=dict(original_response.headers),
            )

        return original_response
    except Exception as e:
        print(f"[AG-UI ERROR] {e}", flush=True)
        import traceback
        traceback.print_exc()
        return JSONResponse({"error": str(e)}, status_code=500)


# Synchronous JSON endpoint — same pipeline, no streaming
async def sync_generate_endpoint(request: Request):
    """
    Run the full dashboard generation pipeline and return the final
    DashboardState as a single JSON response (no SSE streaming).
    """
    if err := verify_api_key(request):
        return err
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON body"}, status_code=400)

    markdown_content = body.get("markdown_content", "").strip()
    if not markdown_content:
        return JSONResponse(
            {"error": "markdown_content is required and must be non-empty"},
            status_code=400,
        )

    if len(markdown_content) > MAX_INPUT_CHARS:
        return JSONResponse(
            {"error": f"Document is {len(markdown_content)} chars (limit {MAX_INPUT_CHARS}); split it into smaller documents."},
            status_code=422,
        )

    state = DashboardState(markdown_content=markdown_content)

    try:
        await run_direct_pipeline(state)
    except Exception as e:
        print(f"[SYNC ERROR] {e}", flush=True)
        import traceback
        traceback.print_exc()
        if "maximum context length" in str(e):
            # Reason: a clear client error instead of an opaque provider 400 wrapped in a 500.
            return JSONResponse(
                {"error": "Document is too large for the model context window; split it into smaller documents."},
                status_code=422,
            )
        return JSONResponse({"error": str(e)}, status_code=500)

    return JSONResponse(state.model_dump())


# Plan and per-section endpoints: the app plans without a model call, then builds sections in parallel
async def generate_plan_endpoint(request: Request):
    """Split source blocks into sections (no LLM call)."""
    if err := verify_api_key(request):
        return err
    return await plan_response(request)


async def generate_section_endpoint(request: Request):
    """Build one section: components with section-scoped ids, row groups and source references."""
    if err := verify_api_key(request):
        return err
    return await section_response(request)


async def generate_short_endpoint(request: Request):
    """Shorter text for the over-budget fields of a section's final components, checked in code."""
    if err := verify_api_key(request):
        return err
    return await short_response(request)


# Info endpoint for debugging / CopilotKit compatibility
async def info_endpoint(request: Request):
    """Return agent information."""
    if err := verify_api_key(request):
        return err
    return JSONResponse({
        "name": "Second Brain Dashboard Agent",
        "version": "1.0.0",
        "protocol": "ag-ui",
        "description": "Generate interactive dashboards from markdown research documents",
    })


# Health endpoint
async def health_endpoint(request: Request):
    """Health check endpoint."""
    return JSONResponse({
        "status": "healthy",
        "agent_ready": bool(os.getenv("OPENROUTER_API_KEY")),
    })


# GET handler for root to help with debugging/discovery
async def root_get_endpoint(request: Request):
    """Return AG-UI endpoint info for GET requests."""
    if err := verify_api_key(request):
        return err
    return JSONResponse({
        "protocol": "ag-ui",
        "version": "1.0.0",
        "endpoints": {
            "run_agent": "POST /",
            "generate_sync": "POST /api/generate",
            "generate_plan": "POST /generate/plan",
            "generate_section": "POST /generate/section",
            "generate_short": "POST /generate/short",
            "info": "GET /info",
            "health": "GET /health",
        },
        "description": "Second Brain Dashboard Agent - POST to / to run the agent",
    })


# Combined handler for root path
async def root_handler(request: Request):
    """Handle both GET and POST for root path."""
    if request.method == "POST":
        return await ag_ui_endpoint(request)
    return await root_get_endpoint(request)


# Add routes to the app
app.routes.append(Route("/", root_handler, methods=["GET", "POST"]))
app.routes.append(Route("/api/generate", sync_generate_endpoint, methods=["POST"]))
app.routes.append(Route("/generate/plan", generate_plan_endpoint, methods=["POST"]))
app.routes.append(Route("/generate/section", generate_section_endpoint, methods=["POST"]))
app.routes.append(Route("/generate/short", generate_short_endpoint, methods=["POST"]))
app.routes.append(Route("/info", info_endpoint, methods=["GET"]))
app.routes.append(Route("/health", health_endpoint, methods=["GET"]))


# CORS — restrict origins via ALLOWED_ORIGINS env var (comma-separated)
# Falls back to permissive "*" for local development only
from starlette.middleware.cors import CORSMiddleware

_raw_origins = os.getenv("ALLOWED_ORIGINS", "")
ALLOWED_ORIGINS = (
    [o.strip() for o in _raw_origins.split(",") if o.strip()]
    if _raw_origins
    else ["http://localhost:3010", "http://localhost:5173", "http://127.0.0.1:3010", "http://127.0.0.1:5173"]
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)



if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=BACKEND_PORT, reload=True)
