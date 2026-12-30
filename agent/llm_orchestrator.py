"""
LLM Orchestrator - Actual LLM-powered dashboard generation using OpenRouter.

This module replaces the heuristic-based orchestrate_dashboard with real LLM calls
using OpenRouter API to intelligently select and generate A2UI components based
on the content analysis.
"""

import asyncio
import os
import json
import random
import re
from functools import partial
from typing import AsyncGenerator
import httpx
from dotenv import load_dotenv
from section_orchestrator import should_use_section_path, orchestrate_sections, drop_broken_records, name_cards, _contains, _fold, STEP_WORD

from a2ui_generator import (
    A2UIComponent,
    generate_component,
    generate_id,
    reset_id_counter,
    VALID_COMPONENT_TYPES,
    is_valid_external_url,
    # Component generators
    generate_tldr,
    generate_key_takeaways,
    generate_stat_card,
    generate_code_block,
    generate_step_card,
    generate_callout_card,
    generate_video_card,
    generate_repo_card,
    generate_link_card,
    generate_data_table,
    generate_headline_card,
    generate_table_of_contents,
    generate_quote_card,
    generate_comparison_table,
    generate_checklist_item,
    generate_bullet_point,
    generate_section,
    generate_grid,
    generate_expert_tip,
    generate_tag,
    generate_badge,
    # Additional component generators
    generate_trend_indicator,
    generate_metric_row,
    generate_comparison_bar,
    generate_ranked_item,
    generate_pro_con_item,
    generate_accordion,
    generate_executive_summary,
    generate_tool_card,
    generate_book_card,
    generate_timeline_event,
)
from logger import logger
from content_analyzer import parse_markdown, ContentAnalysis, _classify_heuristic, _extract_entities
from jev_classifier import classify_document_type
from codex_backend import backend_is_codex, call_codex, codex_model
from usage import record_usage
from prompts import (
    FIGURE_KINDS,
    VERBATIM_COPY_RULE,
    format_content_analysis_prompt,
    format_layout_selection_prompt,
    format_component_selection_prompt,
    validate_component_variety,
)

# Load environment variables
load_dotenv()

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
# OpenRouter attributes usage/rate-limits by HTTP-Referer; override per-deploy via env.
OPENROUTER_REFERER = os.getenv("OPENROUTER_REFERER", "https://www.pearlhq.app")

# Default semantic zones for each component type
# These are used when the LLM doesn't specify a zone
COMPONENT_DEFAULT_ZONES = {
    # Hero zone - prominent top-level content
    "tldr": "hero",
    "headlineCard": "hero",

    # Metrics zone - statistics and data
    "statCard": "metrics",
    "metricRow": "metrics",

    # Insights zone - key findings and observations
    "keyTakeaways": "insights",
    "calloutCard": "insights",
    "quoteCard": "insights",

    # Content zone - detailed information
    "codeBlock": "content",
    "dataTable": "content",
    "stepCard": "content",
    "bulletList": "content",
    "comparisonTable": "content",
    "proConItem": "content",
    "timelineEvent": "content",
    "vsCard": "content",

    # Resources zone - links and references
    "linkPreview": "resources",
    "profileCard": "resources",
}

# Default width hints for each component type
# These are used when the LLM doesn't specify a width_hint
COMPONENT_DEFAULT_WIDTHS = {
    # Full width components
    "tldr": "full",
    "codeBlock": "full",
    "dataTable": "full",
    "comparisonTable": "full",
    "timelineEvent": "full",
    "bulletList": "full",
    "stepCard": "full",
    "metricRow": "full",

    # Half width components
    "keyTakeaways": "half",
    "quoteCard": "half",
    "calloutCard": "half",
    "vsCard": "half",
    "proConItem": "half",
    "headlineCard": "half",

    # Third width components (3-column grid on desktop)
    "statCard": "third",
    "linkPreview": "third",
    "profileCard": "third",
}


async def call_llm(prompt: str, system_prompt: str = "", max_tokens: int = 4000, temperature: float = 0.7, model: str | None = None) -> str:
    """
    Call OpenRouter LLM API with the given prompt.

    Args:
        prompt: The user prompt to send
        system_prompt: Optional system prompt
        max_tokens: Maximum tokens in the response
        temperature: Sampling temperature (lower = more precise)
        model: Optional model override for this call (default: GENERATE_MODEL / OPENROUTER_MODEL)

    Returns:
        The LLM response text
    """
    if backend_is_codex():
        text = await call_codex(prompt, system_prompt, model_override=model)
        # Reason: call_codex returns only the text, so a Codex call counts but reports no tokens.
        record_usage(codex_model(model), None)
        return text

    api_key = os.getenv("OPENROUTER_API_KEY")
    # Reason: GENERATE_MODEL (env: .env locally, Modal secret in prod) wins over the legacy OPENROUTER_MODEL.
    model = model or os.getenv("GENERATE_MODEL") or os.getenv("OPENROUTER_MODEL", "anthropic/claude-sonnet-4.6")

    if not api_key:
        raise ValueError("OPENROUTER_API_KEY not set in environment")

    print(f"[llm] model={model} reasoning_effort={os.getenv('OPENROUTER_REASONING_EFFORT')}", flush=True)
    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": prompt})

    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    # Reason: optional OpenRouter reasoning effort (low|medium|high) for reasoning models; unset = provider default.
    effort = os.getenv("OPENROUTER_REASONING_EFFORT")
    if effort:
        payload["reasoning"] = {"effort": effort}

    max_attempts = 3
    async with httpx.AsyncClient(timeout=120.0) as client:
        for attempt in range(1, max_attempts + 1):
            response = await client.post(
                f"{OPENROUTER_BASE_URL}/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                    "HTTP-Referer": OPENROUTER_REFERER,
                    "X-Title": "Second Brain Research Dashboard",
                },
                json=payload,
            )
            if response.status_code == 200:
                body = response.json()
                record_usage(model, body.get("usage"))
                return body["choices"][0]["message"]["content"]

            # Reason: retry only rate limits and server errors; other 4xx are caller bugs.
            retryable = response.status_code == 429 or response.status_code >= 500
            logger.error(f"[LLM] Status {response.status_code} (attempt {attempt}/{max_attempts}, body {len(response.text)} chars)")
            if not retryable or attempt == max_attempts:
                raise Exception(f"LLM API error: {response.status_code} (body {len(response.text)} chars)")
            await asyncio.sleep(2 ** attempt + random.uniform(0, 1))


def extract_json_from_response(response: str) -> dict:
    """
    Extract JSON from LLM response, handling markdown code blocks and truncated responses.

    Args:
        response: Raw LLM response text

    Returns:
        Parsed JSON dictionary
    """
    # Try to find JSON in code blocks first
    json_match = re.search(r'```(?:json)?\s*([\s\S]*?)```', response)
    if json_match:
        json_str = json_match.group(1).strip()
    else:
        # Try to find raw JSON
        json_match = re.search(r'\{[\s\S]*\}', response)
        if json_match:
            json_str = json_match.group(0)
        else:
            json_str = response

    try:
        return json.loads(json_str)
    except json.JSONDecodeError as e:
        logger.warning(f"[JSON] Parse error: {e}")
        # Try to recover truncated JSON by extracting complete component objects
        recovered = _recover_truncated_components(json_str)
        if recovered:
            logger.info(f"[JSON] Recovered {len(recovered)} components from truncated response")
            return {"components": recovered}
        logger.debug(f"[JSON] Raw response: {len(response)} chars")
        return {}


def _recover_truncated_components(json_str: str) -> list[dict]:
    """
    Recover individual component objects from a truncated JSON response.
    Finds the components array and extracts all complete JSON objects from it.
    """
    # Find the start of the components array
    match = re.search(r'"components"\s*:\s*\[', json_str)
    if not match:
        return []

    array_start = match.end()
    components = []
    pos = array_start

    # Extract complete JSON objects one at a time
    while pos < len(json_str):
        # Skip whitespace and commas
        while pos < len(json_str) and json_str[pos] in ' \t\n\r,':
            pos += 1
        if pos >= len(json_str) or json_str[pos] != '{':
            break

        # Find the matching closing brace
        depth = 0
        start = pos
        in_string = False
        escape_next = False
        for i in range(start, len(json_str)):
            c = json_str[i]
            if escape_next:
                escape_next = False
                continue
            if c == '\\' and in_string:
                escape_next = True
                continue
            if c == '"' and not escape_next:
                in_string = not in_string
                continue
            if in_string:
                continue
            if c == '{':
                depth += 1
            elif c == '}':
                depth -= 1
                if depth == 0:
                    # Found complete object
                    try:
                        obj = json.loads(json_str[start:i+1])
                        components.append(obj)
                    except json.JSONDecodeError:
                        pass
                    pos = i + 1
                    break
        else:
            # Reached end without finding matching brace — truncated
            break

    return components


async def analyze_content_with_llm(markdown_content: str) -> dict:
    """
    Classify markdown content.

    document_type comes from Jev (one System One request, probability-gated); title and entities come
    from the parser. On any Jev failure or abstention the heuristic classifier decides.

    Args:
        markdown_content: Raw markdown content

    Returns:
        Content analysis dictionary
    """
    parsed = parse_markdown(markdown_content)

    try:
        document_type, confidence = await classify_document_type(markdown_content)
        reasoning = "Classified by Jev (System One)"
    except Exception as e:
        logger.warning(f"[LLM] Jev classification unavailable, using heuristic: {e}")
        document_type = _classify_heuristic(markdown_content, parsed)
        confidence = 0.5
        reasoning = "Fallback to heuristic analysis"

    result = {
        "document_type": document_type,
        "title": parsed.get("title", "Untitled"),
        "entities": _extract_entities(markdown_content),
        "confidence": confidence,
        "reasoning": reasoning,
    }

    logger.info(f"[LLM] Content analyzed: {result['document_type']}")
    return result


async def select_layout_with_llm(content_analysis: dict) -> dict:
    """
    Use LLM to select optimal layout based on content analysis.

    Args:
        content_analysis: Content analysis results

    Returns:
        Layout selection dictionary
    """
    system_prompt = """You are an expert UI/UX designer. Select optimal layouts and return structured JSON.
Always respond with valid JSON only, no additional text."""

    prompt = format_layout_selection_prompt(content_analysis)

    logger.info("[LLM] Selecting layout...")
    response = await call_llm(prompt, system_prompt)
    result = extract_json_from_response(response)

    # Provide defaults if parsing failed
    if not result or "layout_type" not in result:
        result = {
            "layout_type": "summary_layout",
            "confidence": 0.5,
            "reasoning": "Default layout selection",
            "alternative_layouts": ["list_layout", "news_layout"],
            "component_suggestions": ["TLDR", "KeyTakeaways", "StatCard", "CalloutCard"]
        }

    logger.info(f"[LLM] Layout selected: {result.get('layout_type', 'unknown')}")
    return result


async def select_components_with_llm(
    content_analysis: dict,
    layout_decision: dict,
    markdown_content: str,
    extra_instructions: str = "",
    allow_empty: bool = False,
) -> list[dict]:
    """
    Use LLM to select and configure A2UI components.

    Args:
        content_analysis: Content analysis results
        layout_decision: Layout selection results
        markdown_content: Original markdown for context

    Returns:
        List of component specifications
    """
    system_prompt = f"""You are an expert A2UI component architect. Generate diverse dashboard components.
CRITICAL: You MUST return valid JSON with a "components" array containing component specifications.
Each component needs: component_type, priority, zone, and props with the document's own text.
{VERBATIM_COPY_RULE}
RULES:
1. Cover ALL sections of the document - do NOT stop at the first few sections.
2. Use at least 6 different component types. No single type should exceed 40% of components (except stepCard and timelineEvent: one card per step or event, however many).
3. Never place 3+ consecutive components of the same type, except stepCard: a numbered list of steps or actions is one stepCard per step, however many in a row (ranked lists and numbered findings go to keyTakeaways or bulletList), and timelineEvent: one per dated event.
4. Match component types to content: quotes->quoteCard, news stories->headlineCard, stats->statCard, dated events->timelineEvent, pros and cons->proConItem, options compared on the same points->comparisonTable.
5. Use as many components as needed to hold all of the text."""

    prompt = format_component_selection_prompt(content_analysis, layout_decision)

    doc_content = markdown_content

    prompt += f"""

## Actual Document Content (use this to populate component props)

{doc_content}

CRITICAL: You must generate components covering ALL sections and topics above, not just the first few.
Copy the document's REAL text word for word into component props.
Return JSON with "components" array."""
    prompt += extra_instructions

    logger.info(f"[LLM] Selecting components... (prompt length: {len(prompt)} chars)")
    try:
        # Reason: picking components is easy; COMPONENT_MODEL lets it use a cheaper model than GENERATE_MODEL.
        response = await call_llm(prompt, system_prompt, max_tokens=16000, temperature=0.4, **({"model": m} if (m := os.getenv("COMPONENT_MODEL")) else {}))
        logger.info(f"[LLM] Response received ({len(response)} chars)")
    except Exception as e:
        logger.error(f"[LLM] Component selection failed: {e}")
        import traceback
        traceback.print_exc()
        raise

    result = extract_json_from_response(response)

    components = result.get("components", [])

    # Reason: on the section path the verbatim gap-fill renders the section's text, so an
    # empty selection (e.g. a section holding only a sub-heading) is not a failure.
    if not components and allow_empty:
        logger.warning("[LLM] No components selected; section text kept by gap-fill")
        return []

    if not components:
        logger.error(f"[LLM] No components parsed from a response of {len(response)} chars")
        raise ValueError(f"LLM returned no components. Parsed keys: {list(result.keys())}. Response length: {len(response)}. First 200 chars: {response[:200]}")

    # Validate variety
    variety = validate_component_variety(components)
    logger.info(f"[LLM] Components selected: {len(components)}, unique types: {variety['unique_types_count']}")
    if not variety['valid']:
        for violation in variety.get('violations', []):
            logger.warning(f"[VARIETY] {violation}")

    return components


def apply_layout_and_zone(component: A2UIComponent, spec: dict) -> A2UIComponent:
    """
    Apply layout width hint and semantic zone to a component.

    Uses the width_hint and zone from the spec if provided, otherwise falls back
    to the defaults for the component type.

    Args:
        component: The built A2UIComponent
        spec: Original component spec that may contain width_hint and zone

    Returns:
        Component with layout and zone fields set
    """
    # Get component type (strip legacy a2ui. prefix if present)
    component_type = component.type.replace("a2ui.", "")

    # Check for explicit width_hint in spec
    props = spec.get("props", {})
    explicit_width = props.get("width_hint") or spec.get("width_hint")

    # Use explicit width or fall back to default
    width = explicit_width or COMPONENT_DEFAULT_WIDTHS.get(component_type, "full")

    # Apply the layout
    component.layout = {"width": width}

    # Check for explicit zone in spec
    explicit_zone = spec.get("zone")

    # Case-insensitive lookup for zone defaults
    # Build a lowercase mapping for robust lookups
    zone_lookup_key = component_type
    default_zone = COMPONENT_DEFAULT_ZONES.get(zone_lookup_key)

    # If not found, try case-insensitive lookup
    if default_zone is None:
        lower_key = component_type.lower()
        for key, value in COMPONENT_DEFAULT_ZONES.items():
            if key.lower() == lower_key:
                default_zone = value
                logger.debug(f"[ZONE] Case-insensitive match: '{component_type}' → '{key}' → zone='{value}'")
                break

    # Final fallback to "content"
    if default_zone is None:
        default_zone = "content"
        logger.debug(f"[ZONE] No default zone for '{component_type}', using 'content'")

    # Use explicit zone or fall back to default
    zone = explicit_zone or default_zone

    # Debug logging for zone assignment
    logger.debug(f"[ZONE] {component_type}: explicit_zone={explicit_zone!r}, default={default_zone}, final={zone}")

    # Apply the zone
    component.zone = zone

    return component


# stepCard props that can hold the steps themselves (the prompt gives the model no schema, so it picks one).
STEP_LIST_KEYS = ("steps", "items", "list")
STEP_TEXT_KEYS = ("description", "content", "text", "body", "summary")
STEP_EXTRA_KEYS = ("detail", "details", "additional_content")
_DIGIT = r"[0-9\u0660-\u0669\u06f0-\u06f9]"
# A list marker (numbered, or a dash bullet): "1." / "1)" / "1-" (also Arabic-Indic digits), "Step 1:" / "الخطوة ١:", or a dash bullet not followed by a figure.
# Reason: only 1-2 digit markers, so a leading year ("2026. ...") or amount is never stripped.
_STEP_NUMBER_PART = rf"{STEP_WORD}\s*{_DIGIT}{{1,2}}\s*[:.\-)]\s*|{_DIGIT}{{1,2}}\s*[.)\-\u2013]\s+"
_STEP_NUMBER_RE = re.compile(rf"^\s*(?:{_STEP_NUMBER_PART})", re.IGNORECASE)
_STEP_MARKER_RE = re.compile(rf"^\s*(?:{_STEP_NUMBER_PART}|[-*\u2022]\s+(?!{_DIGIT}))", re.IGNORECASE)
# Props that never carry source text.
LAYOUT_PROP_KEYS = frozenset({"width_hint", "zone", "priority", "type", "id", "level", "sentiment", "icon", "highlight", "trend", "step_number"})
# A fallback text must be a sentence, not a style value ("warning", "blue team").
MIN_UNSOURCED_WORDS = 3


def _keys_summary(props: dict) -> str:
    """Prop keys for a log line: the count and the first 3 keys cut to 32 chars. Never values (keys can carry content)."""
    return f"{len(props)} keys, first: {[str(k)[:32] for k in list(props)[:3]]}"


def _step_number(props: dict) -> int:
    """The explicit step number a spec carries (0 when none)."""
    return next((n for k in ("step_number", "number", "step") if isinstance(n := props.get(k), int) and not isinstance(n, bool) and n > 0), 0)


def _strip_marker(text: str, marker: re.Pattern = _STEP_MARKER_RE) -> str:
    return marker.sub("", text, count=1).strip()


def _step_entry(item) -> dict:
    """One step of a list: a string is the step's title; an object keeps its keys, text-only becomes the title."""
    if isinstance(item, dict):
        entry = {k: v for k, v in item.items() if v is not None}
        if not _text(entry.get("title")):
            key = next((k for k in STEP_TEXT_KEYS if _text(entry.get(k))), None)
            if key:
                entry["title"] = entry.pop(key)
        return entry
    text = _strip_marker(_text(item))
    return {"title": text} if text else {}


_NESTED_DASH_RE = re.compile(r"^[-*\u2022]\s+")


def _split_numbered_text(value: str, numbered_only: bool = False) -> tuple[str, list[dict]]:
    """
    (text before the first marker, the steps) of a text with at least 2 marked lines; ("", []) otherwise. Numbered
    markers win: when 2+ lines are numbered, dash lines under a step are that step's nested items (its `description`, one
    per line, marker removed). An unmarked line continues the step above it.
    """
    lines = [ln.strip() for ln in value.splitlines() if ln.strip()]
    if sum(bool(_STEP_NUMBER_RE.match(ln)) for ln in lines) >= 2:
        marker = _STEP_NUMBER_RE
    elif not numbered_only and sum(bool(_STEP_MARKER_RE.match(ln)) for ln in lines) >= 2:
        marker = _STEP_MARKER_RE
    else:
        return "", []
    preface: list[str] = []
    steps: list[dict] = []
    for ln in lines:
        if marker.match(ln):
            steps.append({"title": _strip_marker(ln, marker)})
        elif steps and marker is _STEP_NUMBER_RE and _NESTED_DASH_RE.match(ln):
            # Reason: a nested bullet belongs to its parent step, never to the step title and never to a step of its own.
            nested = _NESTED_DASH_RE.sub("", ln, count=1)
            steps[-1]["description"] = f"{steps[-1]['description']}\n{nested}" if "description" in steps[-1] else nested
        elif steps:
            steps[-1]["title"] = f"{steps[-1]['title']} {ln}"
        else:
            preface.append(ln)
    return " ".join(preface), [s for s in steps if s["title"]]


def _split_steps(props: dict) -> tuple[list[dict], dict]:
    """(the separate steps a stepCard spec carries, the wrapper's own props to keep). ([], {}) when it is one step."""
    for key in STEP_LIST_KEYS:
        items = props.get(key)
        if isinstance(items, list) and items:
            steps = [e for e in map(_step_entry, items) if e]
            if steps:
                return steps, {k: v for k, v in props.items() if k != key}
    # Reason: with a title the text is that step's own detail, so only a NUMBERED list in it is a list of steps.
    titled = bool(_text(props.get("title")))
    for key in STEP_TEXT_KEYS:
        if isinstance(value := props.get(key), str):
            preface, steps = _split_numbered_text(value, numbered_only=titled)
            if steps:
                rest = {k: v for k, v in props.items() if k != key}
                return steps, {**rest, **({"preface": preface} if preface else {})}
    return [], {}


def _wrapper_callouts(spec: dict, wrapper: dict) -> tuple[list[dict], list[dict]]:
    """
    The own text of a stepCard that was split into steps, as callout specs (before the steps, after the steps):
    title, description and text before the list come first; detail fields come after the list.
    """
    def callout(title: str, content: str) -> list[dict]:
        if not title and not content:
            return []
        return [{**{k: v for k, v in spec.items() if k != "props"}, "component_type": "calloutCard", "props": {"title": title, "content": content}}]

    head = " ".join(t for t in [_first_text(wrapper, *STEP_TEXT_KEYS), _text(wrapper.get("preface"))] if t)
    return callout(_text(wrapper.get("title")), head), callout("", _first_text(wrapper, *STEP_EXTRA_KEYS))


# "Revenue: 90,000 SAR": a label, a colon and a figure of a few words.
_LABELLED_FIGURE_RE = re.compile(r"^(?P<label>[^:\uff1a]+)[:\uff1a]\s*(?P<value>(?=\D{0,12}\d)\S+(?:\s+\S+){0,3})$")


def _number_cards(props: dict) -> list[dict]:
    """The numbers of a metricRow as statCard props, one card each. A number given as one text is split at its colon."""
    listed = next((v for k in ("metrics", "items", "stats", "values") if isinstance(v := props.get(k), list) and v), None)
    cards = []
    for metric in listed if listed is not None else [props]:
        card = {**metric} if isinstance(metric, dict) else {"label": _text(metric)}
        label = _first_text(card, "label", "title", "name", "text")
        if not _text(card.get("value")) and (match := _LABELLED_FIGURE_RE.match(label)):
            card["value"], label = match["value"], match["label"].strip()
        cards.append({**card, "label": label})
    return cards


def expand_component_specs(specs: list[dict]) -> list[dict]:
    """
    Expand component specs that contain batched items into individual specs.

    This handles ProConItem specs that have multiple items in an 'items' array,
    converting them into individual specs for each item.

    Args:
        specs: List of component specifications

    Returns:
        Expanded list with batched items converted to individual specs
    """
    expanded = []

    for spec in specs:
        component_type = spec.get("component_type", "")
        props = spec.get("props", {})

        # Reason: models put a whole numbered list into one stepCard ({"steps": [...]}); a spec is one step.
        # The web app renumbers runs of stepCards (lib/visualize/build-merge.ts), so numbers only run 1..n inside one split.
        if component_type == "stepCard" and isinstance(props, dict):
            steps, wrapper = _split_steps(props)
            if steps:
                before, after = _wrapper_callouts(spec, wrapper)
                expanded.extend(before)
                for n, step in enumerate(steps, 1):
                    expanded.append({**spec, "props": {**step, "step_number": n, **({"width_hint": props["width_hint"]} if "width_hint" in props else {})}})
                expanded.extend(after)
                continue

        # Reason: one number, one card, one rule (section_orchestrator.true_number_cards); models also shape a metricRow in many ways.
        if str(component_type).lower() in ("metricrow", "metric_row") and isinstance(props, dict):
            expanded.extend({**spec, "component_type": "statCard", "props": card} for card in _number_cards(props))
            continue

        # Handle ProConItem with multiple items
        if component_type == "ProConItem":
            items = props.get("items", [])
            item_type = props.get("type", "").lower()

            if items and isinstance(items, list) and len(items) > 1:
                is_pro = item_type in ("pro", "pros")
                is_con = item_type in ("con", "cons")

                if is_pro or is_con:
                    # Expand each item into its own ProConItem spec
                    for item in items:
                        expanded.append({
                            "component_type": "ProConItem",
                            "priority": spec.get("priority", "medium"),
                            "props": {
                                "type": "pro" if is_pro else "con",
                                "label": item,
                            }
                        })
                    continue

        # Handle bulletList with multiple items
        if component_type == "bulletList":
            items = props.get("items", [])
            if items and isinstance(items, list) and len(items) > 1:
                for item in items:
                    expanded.append({
                        "component_type": "bulletList",
                        "priority": spec.get("priority", "medium"),
                        "width_hint": spec.get("width_hint"),
                        "zone": spec.get("zone"),
                        "props": {
                            "text": item if isinstance(item, str) else str(item),
                        }
                    })
                continue

        # Keep spec as-is for all other cases
        expanded.append(spec)

    return expanded


def _text(value) -> str:
    """Display text of a prop however the model shaped it: str, list of strings (joined), number; None -> ''."""
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, tuple)):
        return " ".join(t for t in (_text(v) for v in value) if t)
    if isinstance(value, dict):
        return _text(next((value[k] for k in ("text", "content", "value", "description") if k in value), None))
    return ""


def _first_text(props: dict, *keys: str) -> str:
    """First non-empty text among the alias keys."""
    return next((t for k in keys if (t := _text(props.get(k)))), "")


def _echoes(title: str, body: str) -> bool:
    """True when `body` is the title again: equal after folding, or starting with the title as a full sentence (ends in . ! ? or the Arabic ?)."""
    ft, fb = _fold(title), _fold(body)
    if not ft:
        return False
    return ft == fb or (title.strip()[-1] in ".!?\u061f" and fb.startswith(f"{ft} "))


def _without_title(title: str, body: str) -> str:
    """`body` minus a leading repeat of `title` ('' when it is only the title); unchanged when it does not repeat it."""
    if not _echoes(title, body):
        return body
    if _fold(title) == _fold(body):
        return ""
    stripped = body.strip()
    return stripped[len(title.strip()):].lstrip(" -:\u2013\u2014") if stripped.startswith(title.strip()) else body


def _text_card(title: str, content: str, origin: str) -> A2UIComponent:
    """A component that cannot be its own type keeps its text as a calloutCard (never dropped)."""
    logger.warning(f"[FALLBACK] {origin} -> calloutCard (text kept)")
    return generate_callout_card(type="info", title="" if _echoes(title, content) else title, content=content)


def _leaf_texts(value) -> list[str]:
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, (list, tuple)):
        return [t for v in value for t in _leaf_texts(v)]
    if isinstance(value, dict):
        return [t for k, v in value.items() if k not in LAYOUT_PROP_KEYS for t in _leaf_texts(v)]
    return []


def _unreadable(component_type: str, props: dict, source: str | None) -> A2UIComponent | None:
    """
    Props in a shape the builder does not know: the texts in them that are real text are kept as a calloutCard.
    Real text = 3+ words (a style value like "warning" or "blue team" is never shown), and, when the section source is
    known, a whole-word match of it (the short and sections pipelines both restore the rest from the source). Only keys are logged.
    """
    folded = _fold(source) if source else None
    texts = [t for t in _leaf_texts(props) if len(t.split()) >= MIN_UNSOURCED_WORDS and (folded is None or _contains(folded, _fold(t)))]
    if texts:
        return _text_card("", "\n".join(texts), f"{component_type} with unrecognised props ({_keys_summary(props)})")
    logger.warning(f"[SKIP] {component_type}: no source text in props ({_keys_summary(props)})")
    return None


# A stat value is a figure; a sentence in it means the model used statCard as a text card.
STAT_VALUE_MAX_WORDS = 4
QUOTE_MARKS = "\"\u201c\u201d\u00ab\u00bb"
CALLOUT_TYPES = frozenset({"info", "warning", "success", "error", "tip", "note"})


def _figure_block(props: dict) -> A2UIComponent | None:
    """A figureBlock carries a FigureSpec the app renders; a spec the app would drop (bad kind, < 2 labelled items) is skipped here."""
    figure = props.get("spec")
    if not isinstance(figure, dict):
        logger.warning("[SKIP] figureBlock: spec is missing or not an object")
        return None
    if figure.get("kind") not in FIGURE_KINDS:
        logger.warning(f"[SKIP] figureBlock: unknown kind {figure.get('kind')!r} (expected one of {sorted(FIGURE_KINDS)})")
        return None
    items = figure.get("items")
    if not isinstance(items, list) or sum(isinstance(i, dict) and bool(_text(i.get("label"))) for i in items) < 2:
        logger.warning("[SKIP] figureBlock: needs at least two items with a label")
        return None
    title = _first_text(figure, "title") or _text(props.get("title"))
    if not title:
        logger.warning("[SKIP] figureBlock: missing required title")
        return None
    out: dict = {"title": title, "spec": figure}
    if caption := _text(props.get("caption")):
        out["caption"] = caption
    return generate_component("figureBlock", out)


# Reason: the model sometimes puts zero-width space / word joiner / BOM inside a word; they make a copied sentence differ from
# its source (the repeat and coverage checks fold them into spaces). U+200C / U+200D are real letters-joiners in Arabic and Persian: kept.
_INVISIBLE_RE = re.compile("[\u200b\u2060\ufeff]")


def _strip_invisible(value):
    """The value with U+200B, U+2060 and U+FEFF removed from every string in it (lists and dicts included)."""
    if isinstance(value, str):
        return _INVISIBLE_RE.sub("", value)
    if isinstance(value, list):
        return [_strip_invisible(v) for v in value]
    if isinstance(value, dict):
        return {k: _strip_invisible(v) for k, v in value.items()}
    return value


def _plain_item_lines(text: str) -> str:
    """Nested items as plain lines (the web shows a step description as plain text): no indentation, no bullet marker, no empty line."""
    return "\n".join(_NESTED_DASH_RE.sub("", ln.strip(), count=1) for ln in text.splitlines() if ln.strip())


def build_a2ui_component(spec: dict, content_analysis: dict) -> A2UIComponent | None:
    """
    Build an A2UIComponent from a specification dictionary.

    Args:
        spec: Component specification from LLM
        content_analysis: Content analysis for fallback data

    Returns:
        A2UIComponent instance or None if invalid
    """
    component_type = spec.get("component_type", "")
    props = spec.get("props")
    if not isinstance(props, dict):
        props = {}
    # Reason: the one place every model-built component passes (short and sections mode), so every string prop is cleaned once.
    props = _strip_invisible(props)

    # Normalize component type - strip whitespace
    component_type = component_type.strip()

    # Case-insensitive type mapping for robust LLM output handling
    # Maps lowercase versions and legacy a2ui.* names to canonical camelCase types
    COMPONENT_TYPE_CANONICAL = {
        # Direct camelCase (expected from LLM)
        "tldr": "tldr",
        "keytakeaways": "keyTakeaways",
        "statcard": "statCard",
        "metricrow": "metricRow",
        "datatable": "dataTable",
        "headlinecard": "headlineCard",
        "calloutcard": "calloutCard",
        "quotecard": "quoteCard",
        "bulletlist": "bulletList",
        "codeblock": "codeBlock",
        "stepcard": "stepCard",
        "comparisontable": "comparisonTable",
        "vscard": "vsCard",
        "proconitem": "proConItem",
        "timelineevent": "timelineEvent",
        "linkpreview": "linkPreview",
        "profilecard": "profileCard",
        # Legacy a2ui.* PascalCase names (backwards compat)
        "bulletpoint": "bulletList",
        "linkcard": "linkPreview",
        "figureblock": "figureBlock",
    }

    # Try to normalize type (handle various casing from LLM)
    original_type = component_type
    lookup = component_type.lower().replace("a2ui.", "")
    if lookup in COMPONENT_TYPE_CANONICAL:
        component_type = COMPONENT_TYPE_CANONICAL[lookup]
        if original_type != component_type:
            logger.debug(f"[BUILD] Normalized component type: '{original_type}' → '{component_type}'")
    elif component_type and component_type not in COMPONENT_TYPE_CANONICAL.values():
        logger.warning(f"[BUILD] Unknown component type: '{component_type}'")

    source = content_analysis.get("source_text")
    try:
        # Map component types to generator functions
        if component_type == "tldr":
            content = _first_text(props, "content", "text", "body", "summary")
            if not content:
                logger.warning("[SKIP] tldr: no content found in props")
                return None
            content = content.strip()
            if len(content) > 300:
                content = content[:297] + "..."
            return generate_tldr(content=content, max_length=props.get("max_length", 200))

        elif component_type == "keyTakeaways":
            items = props.get("items")
            if not items or not isinstance(items, list) or not any(isinstance(i, str) and i.strip() for i in items):
                logger.warning("[SKIP] keyTakeaways: no valid items provided by LLM")
                return None
            return generate_key_takeaways(items=[i for i in items if isinstance(i, str) and i.strip()][:5])

        elif component_type == "statCard":
            change_val = props.get("trendValue", props.get("change_value", props.get("change")))
            change_float = None
            if change_val is not None:
                try:
                    change_str = str(change_val).replace(",", "").replace("%", "").replace("+", "")
                    change_float = float(change_str) if change_str else None
                except (ValueError, TypeError):
                    change_float = None

            trend = props.get("trend", "neutral")
            change_type_map = {"up": "positive", "down": "negative", "positive": "positive", "negative": "negative"}
            change_type = change_type_map.get(trend, "neutral")

            title = _first_text(props, "label", "title")
            value = _text(props.get("value"))
            if len(value.split()) > STAT_VALUE_MAX_WORDS:
                return _text_card(title, value, "statCard with a sentence as value")
            # Reason: a bare figure says nothing on its own; the section pipelines show its sentence.
            if value and not title and source:
                logger.warning("[SKIP] statCard: a figure without a label")
                return None
            if not title or not value:
                text = value or _first_text(props, "content", "text", "description")
                if text:
                    return _text_card(title, text, f"statCard missing title or value ({_keys_summary(props)})")
                logger.warning(f"[SKIP] statCard: missing required title or value ({_keys_summary(props)})")
                return None
            return generate_stat_card(
                title=title,
                value=value,
                unit=props.get("unit"),
                change=change_float,
                change_type=change_type,
                highlight=props.get("highlight", False)
            )

        elif component_type == "metricRow":
            metrics_data = props.get("metrics", [])
            if metrics_data and isinstance(metrics_data, list):
                metrics = []
                for m in metrics_data:
                    if isinstance(m, dict) and m.get("label") and m.get("value") is not None:
                        metrics.append({
                            "label": m["label"],
                            "value": m["value"],
                            "unit": m.get("unit", "")
                        })
                if not metrics:
                    logger.warning("[SKIP] metricRow: no valid metrics with label+value in array")
                    return None
                return generate_metric_row(
                    label=props.get("title") or props.get("label", ""),
                    metrics=metrics
                )
            else:
                label = props.get("label") or props.get("title")
                value = props.get("value")
                if not label or value is None:
                    logger.warning(f"[SKIP] metricRow: missing required label or value ({_keys_summary(props)})")
                    return None
                return generate_metric_row(
                    label=label,
                    value=value,
                    unit=props.get("unit", "")
                )

        elif component_type == "dataTable":
            headers = props.get("headers")
            rows = props.get("rows")
            if not headers or not rows:
                logger.warning("[SKIP] dataTable: missing required headers or rows")
                return None
            return generate_data_table(headers=headers, rows=rows)

        elif component_type == "headlineCard":
            headline, label = _text(props.get("headline")), _text(props.get("title"))
            summary = _first_text(props, "subheadline", "subtitle", "summary", "content", "description", "text")
            # Reason: a title next to a headline is the label of that headline's sentence (label first, body after).
            title = label if label and headline and label != headline else headline or label
            if title == label and headline and headline != label:
                summary = " ".join(t for t in (headline, summary) if t)
            if title:
                summary = _without_title(title, summary)
            if not title:
                if summary:
                    return _text_card("", summary, "headlineCard without a title")
                logger.warning("[SKIP] headlineCard: missing required headline/title")
                return None
            return generate_headline_card(
                title=title,
                summary=summary,
                source=props.get("source", ""),
                published_at=props.get("timestamp") or props.get("published_at") or props.get("publishedAt", ""),
                sentiment=props.get("sentiment", "neutral"),
                image_url=props.get("image_url") or props.get("imageUrl")
            )

        elif component_type == "calloutCard":
            title = _text(props.get("title"))
            content = _first_text(props, "content", "text", "body", "description", "summary", "message")
            if not content:
                if title:
                    return _text_card("", title, "calloutCard with only a title")
                return _unreadable("calloutCard", props, source)
            return generate_callout_card(
                type=props.get("type") if props.get("type") in CALLOUT_TYPES else "info",
                # Reason: a model sometimes copies the same sentence into title and content; it is shown once.
                title="" if _echoes(title, content) else title,
                content=content
            )

        elif component_type == "quoteCard":
            text = _first_text(props, "quote", "text", "content", "body")
            if not text:
                return _unreadable("quoteCard", props, source)
            author = _first_text(props, "author", "attribution", "by")
            if not author:
                # Reason: an unattributed passage is the report's own text, not a quotation; no author is invented.
                return _text_card(_text(props.get("title")), text, "quoteCard without an author")
            bare = text.strip(QUOTE_MARKS + "\u060c, ")
            return generate_quote_card(
                # Reason: the app draws its own quotation marks; a comma before the speaker's name belongs to the sentence, not the quote.
                text=text if not bare or any(mark in bare for mark in QUOTE_MARKS) else bare,
                author=author.strip("\u2014\u2013- ") or author,
                source=_text(props.get("source")) or None
            )

        elif component_type == "bulletList":
            # After expansion, each spec has "text". Handle single-item "items" as fallback.
            text = _text(props.get("text"))
            if not text:
                items = props.get("items")
                text = _text(items[0]) if isinstance(items, list) and items else ""
            if not text:
                return _unreadable("bulletList", props, source)
            return generate_bullet_point(text=text)

        elif component_type == "codeBlock":
            code = props.get("code")
            if not code or not code.strip():
                logger.warning("[SKIP] codeBlock: no code content provided by LLM")
                return None
            return generate_code_block(
                code=code,
                language=props.get("language", "text")
            )

        elif component_type == "stepCard":
            title = _text(props.get("title"))
            body = _plain_item_lines(_first_text(props, "description", "content", "text", "body", "summary"))
            extra = _first_text(props, "detail", "details", "additional_content")
            description = " ".join(t for t in (body, extra) if t)
            if not title and not description:
                return _unreadable("stepCard", props, source)
            if not title:
                return _text_card("", description, "stepCard with a description and no title")
            # Reason: a step given as one line has its text as the title and nothing to add (never dropped, nothing invented).
            return generate_step_card(step_number=_step_number(props) or 1, title=title, description=_without_title(title, description))

        elif component_type == "comparisonTable":
            headers = [_text(h) for h in props.get("headers") or []]
            rows = [[_text(cell) for cell in row] for row in props.get("rows") or [] if isinstance(row, list)]
            if not headers or not rows:
                logger.warning(f"[SKIP] comparisonTable: missing headers or rows ({_keys_summary(props)})")
                return None
            return generate_component("comparisonTable", {"headers": headers, "rows": rows})

        elif component_type == "proConItem":
            # Reason: a point cut from a one-line list keeps the comma that divided it.
            raw = props.get("items")
            items = [t for i in (raw if isinstance(raw, list) else []) if (t := _text(i).rstrip("\u060c, "))]
            variant = _text(props.get("variant")).lower()
            if variant not in ("pro", "con") or not items:
                return _unreadable("proConItem", props, source)
            return generate_component("proConItem", {"variant": variant, "title": _text(props.get("title")), "items": items})

        elif component_type == "timelineEvent":
            date, title = _text(props.get("date")), _text(props.get("title"))
            if not date or not title:
                return _unreadable("timelineEvent", props, source)
            return generate_component("timelineEvent", {"date": date, "title": title, "description": _text(props.get("description"))})

        elif component_type == "vsCard":
            item_a = props.get("itemA") or props.get("item_a")
            item_b = props.get("itemB") or props.get("item_b")
            if not item_a or not item_b:
                text = _first_text(props, "content", "text", "description", "summary")
                if text:
                    return _text_card(_text(props.get("title")), text, "vsCard without itemA/itemB")
                logger.warning(f"[SKIP] vsCard: missing required itemA or itemB ({_keys_summary(props)})")
                return None
            return generate_component("vsCard", {
                "itemA": item_a,
                "itemB": item_b,
                "winner": props.get("winner"),
                "criteria": props.get("criteria", []),
            })

        elif component_type == "linkPreview":
            url = props.get("url", "")
            if not is_valid_external_url(url):
                logger.warning(f"[SKIP] linkPreview: invalid URL ({_keys_summary(props)})")
                return None
            return generate_link_card(
                url=url,
                title=props.get("title", "")
            )

        elif component_type == "profileCard":
            name = _text(props.get("name"))
            if not name:
                text = _first_text(props, "bio", "description", "content", "text")
                if text:
                    return _text_card(_first_text(props, "title", "role"), text, "profileCard without a name")
                logger.warning("[SKIP] profileCard: missing required name")
                return None
            return generate_component("profileCard", {
                "name": name,
                "title": _first_text(props, "title", "role"),
                "bio": _first_text(props, "bio", "description"),
                "imageUrl": props.get("imageUrl") or props.get("avatar"),
                "links": props.get("links", [])
            })

        elif component_type == "figureBlock":
            return _figure_block(props)

        else:
            # Unknown component type — skip rather than emit hardcoded fallback
            logger.warning(f"[SKIP] Unknown component type '{component_type}' — no fallback emitted")
            return None

    except Exception as e:
        logger.error(f"[BUILD] Failed to build {component_type}: {e}")
        return None


async def orchestrate_dashboard_with_llm(
    markdown_content: str,
    content_analysis: dict | None = None,
    meta: dict | None = None,
) -> AsyncGenerator[A2UIComponent, None]:
    """
    Main orchestration function that uses LLM to generate dashboard components.

    This is the async generator version that yields components one at a time
    for streaming via SSE.

    Args:
        markdown_content: Raw markdown content to transform

    Yields:
        A2UIComponent instances
    """
    # Reset ID counter for fresh component IDs
    reset_id_counter()

    logger.info("=" * 60)
    logger.info("[ORCHESTRATOR] Starting LLM-powered dashboard generation")
    logger.info("=" * 60)

    # Long structured reports: per-section path so no heading/bullet is lost to condensation
    if should_use_section_path(markdown_content):
        logger.info("[ORCHESTRATOR] Long structured report - using section-by-section path")
        if meta is not None:
            meta["layout_type"] = "report_sections"
        async for component in orchestrate_sections(
            markdown_content,
            select_fn=partial(select_components_with_llm, allow_empty=True),
            build_fn=build_a2ui_component,
            expand_fn=expand_component_specs,
            apply_fn=apply_layout_and_zone,
        ):
            yield component
        return

    # Step 1: Parse markdown structure (fast, no LLM)
    parsed = parse_markdown(markdown_content)
    logger.info(f"[PARSE] Title: {len(parsed.get('title', ''))} chars")
    logger.info(f"[PARSE] Sections: {len(parsed.get('sections', []))}")
    logger.info(f"[PARSE] Code blocks: {len(parsed.get('code_blocks', []))}")

    # Step 2: Analyze content with LLM (reuse precomputed analysis if provided — avoids a duplicate call)
    if content_analysis is None:
        content_analysis = await analyze_content_with_llm(markdown_content)
    else:
        logger.info("[ORCHESTRATOR] Reusing precomputed content analysis (skipped duplicate LLM analyze)")

    # Merge parsed data with LLM analysis
    full_analysis = {
        **content_analysis,
        "sections": parsed.get("sections", []),
        "code_blocks": parsed.get("code_blocks", []),
        "tables": parsed.get("tables", []),
        "links": parsed.get("all_links", []),
        "youtube_links": parsed.get("youtube_links", []),
        "github_links": parsed.get("github_links", []),
    }

    # Step 3: Select layout with LLM
    layout_decision = await select_layout_with_llm(full_analysis)
    if meta is not None:
        meta["layout_type"] = layout_decision.get("layout_type", "")

    # Step 4: Select components with LLM
    component_specs = await select_components_with_llm(
        full_analysis,
        layout_decision,
        markdown_content
    )

    # Step 5: Expand batched specs (e.g., ProConItem with multiple items)
    expanded_specs = expand_component_specs(component_specs)

    # Step 6: Build and yield A2UI components
    logger.info(f"[BUILD] Building {len(expanded_specs)} components (expanded from {len(component_specs)} specs)...")

    components_built = 0
    component_types_used = set()

    for spec in expanded_specs:
        component = build_a2ui_component(spec, {**full_analysis, "source_text": markdown_content})
        # Reason: nothing adds dropped text back here, so a quote whose sentence is only partly on the card stays.
        if component and (component.type == "quoteCard" or drop_broken_records([component], markdown_content)):
            name_cards([component])
            # Apply layout width hints and semantic zone
            component = apply_layout_and_zone(component, spec)

            components_built += 1
            component_types_used.add(component.type)
            logger.info(f"[YIELD] Component {components_built}: {component.type} (id={component.id}, width={component.layout.get('width', 'full')}, zone={component.zone})")
            yield component

    logger.info(f"[COMPLETE] Generated {components_built} components with {len(component_types_used)} unique types")
    logger.info("=" * 60)


async def orchestrate_dashboard_with_llm_list(markdown_content: str) -> list[A2UIComponent]:
    """
    Synchronous list version that collects all components.

    Args:
        markdown_content: Raw markdown content

    Returns:
        List of A2UIComponent instances
    """
    components = []
    async for component in orchestrate_dashboard_with_llm(markdown_content):
        components.append(component)
    return components
