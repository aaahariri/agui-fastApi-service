# API Contract

Base URL: `http://localhost:8000` (configurable via `BACKEND_PORT` env var)

## Authentication

When `API_KEY` env var is set, all `POST` endpoints require a Bearer token:

```
Authorization: Bearer <API_KEY>
```

Returns `401 {"error": "Unauthorized"}` if missing or invalid. Health and info endpoints (`GET /health`, `GET /info`) are public.

If `API_KEY` is empty or unset, auth is skipped (local dev).

---

## POST / — AG-UI Streaming Endpoint

CopilotKit/AG-UI protocol endpoint. Returns an SSE stream of events as the dashboard is generated.

### Request

Sent by CopilotKit's `HttpAgent`. Body follows the AG-UI `RunAgentInput` schema:

```json
{
  "threadId": "uuid",
  "runId": "uuid",
  "state": {
    "markdown_content": "# Your markdown..."
  },
  "messages": [
    { "id": "uuid", "role": "user", "content": "Please analyze this markdown..." }
  ],
  "tools": [],
  "context": []
}
```

### Response

`Content-Type: text/event-stream`

Events are emitted in SCREAMING_SNAKE_CASE format:

| Event | Description |
|-------|-------------|
| `RUN_STARTED` | Agent run has begun |
| `STATE_SNAPSHOT` | Updated `DashboardState` (components accumulate here) |
| `TOOL_CALL_START` / `TOOL_CALL_END` | Tool execution boundaries |
| `TEXT_MESSAGE_*` | Agent text output chunks |
| `RUN_FINISHED` | Final state + agent output |
| `RUN_ERROR` | Pipeline failure |

Each `STATE_SNAPSHOT` contains the full `DashboardState` (see schema below).

---

## POST /api/generate — Synchronous JSON Endpoint

Same pipeline, no streaming. Runs the agent to completion and returns the final state as a single JSON response.

### Request

```json
{
  "markdown_content": "# Your markdown document here..."
}
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `markdown_content` | string | Yes | Non-empty markdown text to transform into a dashboard |

### Response (200)

Returns the complete `DashboardState`:

```json
{
  "markdown_content": "# Your markdown...",
  "document_title": "Extracted Title",
  "document_type": "tutorial",
  "content_analysis": { ... },
  "layout_type": "instructional",
  "components": [
    {
      "type": "tldr",
      "id": "tldr-1",
      "props": { "content": "..." },
      "layout": { "width": "full" },
      "zone": "hero"
    }
  ],
  "status": "complete",
  "progress": 100,
  "current_step": "Dashboard complete!",
  "activity_log": [
    {
      "id": "uuid",
      "message": "Analysis complete: tutorial",
      "timestamp": "2026-03-28T12:00:00",
      "status": "completed"
    }
  ],
  "error_message": null
}
```

### Errors

| Status | Body | Cause |
|--------|------|-------|
| 400 | `{"error": "Invalid JSON body"}` | Malformed JSON |
| 400 | `{"error": "markdown_content is required and must be non-empty"}` | Missing or blank input |
| 422 | `{"error": "..."}` | Document over 120000 characters, or over the model's context window |
| 500 | `{"error": "<message>"}` | Pipeline or LLM failure |

### Latency

This endpoint blocks until the full pipeline completes (content analysis + component generation). Expect 10-30s depending on document length and LLM response times.

---

## POST /generate/plan — Section Plan (no model call)

Splits a document's source blocks into sections. No LLM is called. The caller then builds each section with `POST /generate/section`, in parallel if it wants.

### Request

```json
{
  "source_blocks": [
    { "id": "b1", "kind": "heading", "level": 1, "text": "Report" },
    { "id": "b2", "kind": "paragraph", "text": "Intro text." },
    { "id": "b3", "kind": "heading", "level": 2, "text": "Market" }
  ]
}
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `source_blocks` | array (min 1) | Yes | The document's units in order. Ids must be unique. |
| `source_blocks[].id` | string | Yes | Block id, echoed back in `block_ids` |
| `source_blocks[].kind` | string | Yes | Node kind: `paragraph`, `heading`, `bulletList`, `orderedList`, `taskList`, `dataTable`, `figureBlock`, ... |
| `source_blocks[].text` | string | Yes | The normalised text of the block |
| `source_blocks[].level` | integer 1-6 | Required for `kind: "heading"` | Heading level |
| `source_blocks[].line_depths` | array of integer >= 0 or null | No | List blocks only. One entry per `\n` line of `text`: 0 is top level, 1 or more is nested, null continues the previous item. Absent means every line is top level. The length must match the number of lines. |

Only top-level lines of an `orderedList` are numbered as steps. Nested lines go into the step card's `description`, one per line, without a marker. A `bulletList` is never turned into steps.

### Response (200)

```json
{
  "mode": "sections",
  "sections": [
    { "index": 0, "title": "", "block_ids": ["b1", "b2"] },
    { "index": 1, "title": "Market", "block_ids": ["b3", "b4"] }
  ]
}
```

- `mode` is `"sections"` when the document has 4 or more level-2 headings, or its text is longer than 30000 characters; otherwise `"short"` (one section, index 0, all blocks).
- A level-2 heading starts a section and is that section's first block; `title` is its text.
- Blocks before the first level-2 heading are the preamble, section 0 with `title: ""`. A document that starts with a level-2 heading has no preamble section; indexes still run from 0 without gaps.
- A long document with fewer than 4 level-2 headings is cut at block boundaries into pseudo-sections of about 7000 characters (`title: ""`).
- Every input block id appears in exactly one section, in input order.

### Errors

Every error body is `{"error": "<message>", "retryable": bool}`; validation errors add `"details": [{"loc": [...], "msg": "..."}]`.

| Status | Cause | Retryable |
|--------|-------|-----------|
| 400 | Malformed JSON, or a non-numeric `Content-Length` | No |
| 401 | Missing or wrong API key | No |
| 413 | Request body over 1,000,000 bytes (counted as read, chunked bodies included) | No |
| 422 | Invalid body (empty `source_blocks`, duplicate ids, bad level, heading block without `level`, `line_depths` whose length differs from the number of lines in `text`) or text over 120000 characters | No |

---

## POST /generate/section — Build One Section

Builds one section from the subset of source blocks the plan assigned to it.

### Request

```json
{
  "mode": "sections",
  "index": 1,
  "title": "Market",
  "source_blocks": [
    { "id": "b3", "kind": "heading", "level": 2, "text": "Market" },
    { "id": "b4", "kind": "paragraph", "text": "The market grew 12% in 2025." }
  ]
}
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `mode` | `"short"` or `"sections"` | Yes | `short` runs the short pipeline (classify, layout, components) on the blocks as one section; `sections` runs the per-section builder |
| `index` | integer >= 0 | Yes | Section number `n` used in ids and groups |
| `title` | string | No | Heading text when the first block is not a heading block (a first heading block wins) |
| `source_blocks` | array (min 1) | Yes | The section's blocks, as in `/generate/plan` |

A heading block is never shown as card text. It becomes a deterministic `heading` component with the block's level, and card text that only repeats a heading is removed in code. In `sections` mode the heading at the start of the section comes first, and sub-headings (and every heading inside a pseudo-section) are placed at their source position. In `short` mode each heading is placed before the first card that shows text from a later block, and cards follow source order when the section has headings. The model still sees the headings for context. A section with only a heading makes no model call.

### Response (200)

```json
{
  "components": [
    {
      "type": "heading",
      "id": "s1-1",
      "props": { "text": "Market", "level": 2 },
      "layout": { "width": "full" },
      "zone": "content",
      "source": [{ "block_id": "b3", "start": 0, "end": 6 }]
    },
    {
      "type": "calloutCard",
      "id": "s1-2",
      "props": { "title": "", "content": "The market grew 12% in 2025." },
      "layout": { "width": "half", "group": "s1-row-1" },
      "zone": "insights",
      "source": [{ "block_id": "b4", "start": 0, "end": 28 }]
    }
  ]
}
```

- `id` is `s{index}-{k}`, `k` counting from 1 in output order. Ids and groups depend only on `index`, so they are unique across sections whatever order the sections finish in.
- `layout.group`, when present, is `s{index}-row-{r}`, `r` counting from 1: components with the same group sit side by side. `short` mode does not make rows.
- `source` lists where the component's text came from, in block order:
  - `{block_id, start, end}`: UTF-16 code-unit offsets into the `text` the request carried for that block. Only for `paragraph` and `heading` blocks, and only when the text occurs once.
  - `{block_id, start: null, end: null}`: block-level. Used for tables, figures, text found in a list or other block kind, and text that occurs more than once inside one block.
  - `[]`: no block could be named (for example a text found in several blocks).
- The service copies text word for word; it never rewrites, shortens or translates.

### Errors

Same body shape as `/generate/plan`.

| Status | Cause | Retryable |
|--------|-------|-----------|
| 400 | Malformed JSON, or a non-numeric `Content-Length` | No |
| 401 | Missing or wrong API key | No |
| 413 | Request body over 1,000,000 bytes (counted as read, chunked bodies included) | No |
| 422 | Invalid body (unknown `mode`, negative `index`, empty or duplicate-id `source_blocks`, heading block without `level`, `line_depths` whose length differs from the number of lines in `text`) or text over 120000 characters | No |
| 500 | The section failed (model or pipeline error) | Yes |

### Token usage

Every request to `/generate/plan` and `/generate/section` writes one log line when it ends, including rejected and failed requests:

```
[usage] endpoint=/generate/section section=1 model=anthropic/claude-sonnet-4.6 prompt=1200 completion=300 total=1500 calls=1 usage_reported=1
```

`prompt`, `completion` and `total` sum every model call of the request (`/generate/plan` logs zeros and `calls=0`). `usage_reported` counts the calls whose provider returned token counts; the Codex backend (local only) returns none. The Jev classifier call counts as a call with model `jev`.

---

## POST /generate/short — Shorter Text for Card and Deck

Writes a shorter version of the text fields of a section's final components (the output of `/generate/section`), for the Card and Deck formats. Only fields over their budget are sent to the model, in one model call per request. Every result is checked in code; a component that fails any check gets no short. The full text is never changed.

### Request

```json
{
  "lang": "ar",
  "components": [
    { "id": "s1-2", "type": "calloutCard", "props": { "title": "النمو", "content": "ارتفعت مبيعات الشركة في السوق السعودي بنسبة ٢٥٪ خلال عام ٢٠٢٥ ..." } },
    { "id": "s1-3", "type": "statCard", "props": { "value": "٢٥٪", "label": "نمو المبيعات في السوق السعودي خلال عام ٢٠٢٥ مقارنة بالعام السابق" } }
  ],
  "budgets": {
    "calloutCard": { "title": 40, "content": 190 },
    "statCard": { "label": 70 },
    "keyTakeaways": { "title": 30, "items": 40 }
  }
}
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `lang` | `"ar"` or `"en"` | Yes | Language of the text. Arabic is written in Fusha |
| `components` | array (1 to 100) | Yes | `{id, type, props}` per component, ids unique. Other keys of a section component are ignored |
| `budgets` | object | Yes | Component type -> prop name -> maximum visible characters (integer 1 to 5000). For a list prop (`items`) the budget is per item. A budget for `value` is a 422: a stat value is never sent to the model |

Which fields are shortened: for each component, the props named in `budgets[type]` that hold non-empty text (a string, or a list of strings) and are over budget (for a list, any item over budget). A field within budget is not sent and does not appear in the response; the caller shows its full text. A component with no such field makes no model call and is listed in `rejected` as `"nothing over budget"`.

Visible characters are counted after removing Arabic tashkeel and tatweel and collapsing whitespace runs.

### Response (200)

```json
{
  "short": {
    "s1-2": { "content": "ارتفعت مبيعات الشركة ٢٥٪ في ٢٠٢٥" }
  },
  "rejected": {
    "s1-3": "nothing over budget"
  }
}
```

- Every requested `id` is in exactly one of `short` and `rejected`.
- `short[id]` has exactly the fields that were over budget, keyed by the component's own prop names; a list field is a list with the same number of items, in order.
- `rejected[id]` is a short reason, for logs only; its wording is not part of the contract.

### Checks (per field; any failure rejects the whole component)

| Check | Rule |
|-------|------|
| Form | Not empty; no em dash (`—`), no en dash (`–`), no ellipsis (`…` or `...`) |
| Numbers | Every number in the short is a whole number of the full text, compared with Arabic-Indic digits folded to Latin; the short uses no digit script the full text does not use. Every figure keeps its sign, percent and scale, and a percentage in words is one of the full text |
| Figures | A full text that contains numbers keeps at least one of them (for a list, at least one across all items); a short that drops all of them is rejected |
| Latin and digit tokens | When the full text is mostly Arabic, every run of Latin letters or digits in the short is a whole run of the full text. When it is mostly Latin (English), only names and codes are checked: runs with a digit, ALL-CAPS tokens of 2 or more letters, and capitalized words that do not start a sentence. Ordinary English words may be paraphrased |
| Script | The short is in the full text's main script: at least 30% Arabic letters when the full text is mostly Arabic, at most 70% when it is mostly Latin |
| Length | Each string (each item of a list) is within its budget plus a tolerance of max(2 characters, 5% of the budget), and the field is at most 85% of the full text's visible length (at least 15% shorter; for a list, summed over its items). The client handles a small overshoot with its overflow steps |
| Shape | The model returned the component as an object with exactly the fields sent, each of the same type (string or list) |

Fusha, Arabic proper names and the direction or subject of a figure ("costs grew 25%" for "revenue grew 25%") cannot be checked in code; the prompt asks for them.

### Model

`SHORT_MODEL`, falling back to `COMPONENT_MODEL`, then the `/generate` default. Called through the same backend switch as the other endpoints (Codex locally, OpenRouter when deployed).

### Errors

Same body shape as `/generate/plan`.

| Status | Cause | Retryable |
|--------|-------|-----------|
| 400 | Malformed JSON, or a non-numeric `Content-Length` | No |
| 401 | Missing or wrong API key | No |
| 413 | Request body over 1,000,000 bytes | No |
| 422 | Invalid body (unknown `lang`, empty or over 100 `components`, duplicate ids, a budget outside 1 to 5000, a budget for `value`), or over 120,000 characters of text to shorten | No |
| 500 | The model call failed | Yes |

Model output that is not valid JSON is not an error: every sent component is listed in `rejected`. The request writes one `[usage] endpoint=/generate/short` log line, as above.

---

## DashboardState Schema

Shared output shape for `POST /` and `POST /api/generate`.

| Field | Type | Description |
|-------|------|-------------|
| `markdown_content` | string | Original input |
| `document_title` | string | Extracted document title |
| `document_type` | string | Classification: `tutorial`, `research`, `article`, `guide`, `notes`, `technical_doc`, `overview` |
| `content_analysis` | object | Parsed structure + LLM analysis results |
| `layout_type` | string | Selected layout: `instructional`, `data`, `news`, `list`, `summary`, `reference`, `media` |
| `components` | array | Component specs in camelCase format (see below) |
| `status` | string | `idle` / `analyzing` / `generating` / `complete` / `error` |
| `progress` | integer | 0-100 |
| `current_step` | string | Human-readable status text |
| `activity_log` | array | Timestamped processing events |
| `error_message` | string or null | Error detail when `status` is `error` |

### Component Object

Types use camelCase naming (16 canonical types):

`tldr`, `keyTakeaways`, `statCard`, `metricRow`, `dataTable`, `headlineCard`, `calloutCard`, `quoteCard`, `bulletList`, `codeBlock`, `stepCard`, `comparisonTable`, `vsCard`, `proConItem`, `timelineEvent`, `linkPreview`, `profileCard`, `figureBlock`

`/generate/section` also returns `heading` components (`props: {text, level}`) for the source headings.

`proConItem` is one side of a pros and cons list (`variant` `pro` or `con`, `title`, `items`), `timelineEvent` one dated event (`date`, `title`, `description`), and `comparisonTable` has `headers` and `rows` (lists of strings). These and `quoteCard` are kept only when their fields, joined, are whole source sentences word for word; otherwise the text is shown in another component.

`figureBlock` carries a figure spec (`props.spec` with `kind` one of `bar`, `line`, `flow`, `funnel`, and `items`); the app draws it. A spec with another kind, fewer than two labelled items or no title is dropped.

```json
{
  "type": "statCard",
  "id": "stat-card-1",
  "props": { "value": "$196B", "label": "Market Size", "trend": "up" },
  "layout": { "width": "third" },
  "zone": "metrics"
}
```

---

## Utility Endpoints

| Method | Path | Description |
|--------|------|-------------|
| GET | `/` | Endpoint listing |
| GET | `/info` | Agent name, version, protocol |
| GET | `/health` | `{"status": "healthy", "agent_ready": bool}` |

---

## Retry & Error Recovery

- **`call_llm()` in the orchestrator** retries up to 3 attempts, with exponential backoff, on HTTP 429 and 5xx from OpenRouter. Other 4xx fail at once. After the last attempt the error propagates.
- **Pydantic AI agent** (`POST /` only) uses default `retries=1` (tool validation retries only, not HTTP retries).
- **Content analysis** uses the Jev classifier; if Jev is unavailable or abstains it falls back to heuristic classification and the pipeline continues.
- **Component selection** does not retry beyond `call_llm()`: the error propagates and the request fails with 500 (`/generate/section` marks it `"retryable": true`).
- **Individual component building** is fault-tolerant: a single component failure is skipped, generation continues for the rest.
- **JSON parsing** has truncation recovery: partial/malformed LLM output is recovered where possible.

**Consumer guidance**: Retry 500 errors on your side with backoff (e.g. 1s, 3s, 10s); for `/generate/section`, retry only that section. 4xx errors are not retryable.
