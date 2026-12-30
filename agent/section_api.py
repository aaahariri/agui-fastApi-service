"""
POST /generate/plan and POST /generate/section.

The plan splits the document's source blocks into sections without a model call. A section request builds
ONE section with the existing pipelines (the short pipeline, or the per-section builder) and returns its
components with section-scoped ids (`s{n}-{k}`), row groups (`s{n}-row-{r}`) and source references.
"""

import asyncio
import json
from collections import Counter
from functools import partial
from typing import Annotated, Awaitable, Callable, Literal, TypeVar

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse

from a2ui_generator import A2UIComponent
from agent import DashboardState, run_direct_pipeline
from llm_orchestrator import apply_layout_and_zone, build_a2ui_component, expand_component_specs, select_components_with_llm
from logger import logger
from section_orchestrator import (
    MAX_CONCURRENCY,
    MAX_INPUT_CHARS,
    MIN_SECTIONS,
    PSEUDO_CHUNK_CHARS,
    PSEUDO_MIN_CHARS,
    InputTooLongError,
    _build_section,
    _contains,
    add_number_cards,
    clean_component,
    coverage_components,
    drop_broken_records,
    drop_duplicate_components,
    drop_empty_components,
    drop_repeated_prose,
    drop_steps_echoed_by_lists,
    drop_untraceable_components,
    name_cards,
    order_by_source,
    place_partial_lines,
    restore_step_labels,
    snap_near_copies,
    strip_heading_copies,
    strip_label_colon,
    strip_step_labels,
    _fold,
)
from source_refs import component_refs
from usage import log_usage, start_usage, stop_usage

Mode = Literal["short", "sections"]
_LIST_KINDS = frozenset({"bulletList", "orderedList", "taskList"})
MAX_BODY_BYTES = 1_000_000
# Reason: each level adds two spaces to a line, so an unbounded depth would let a small request build a huge text.
MAX_LIST_DEPTH = 20


class SourceBlock(BaseModel):
    """One unit of the document: its id, its node kind and its normalised text."""

    id: str = Field(min_length=1)
    kind: str = Field(min_length=1)
    text: str
    # Reason: the plan needs the heading level, so a heading block must carry it.
    level: int | None = Field(default=None, ge=1, le=6)
    # Reason: a list block's text is one item per "\n"-separated line; line_depths has one entry per line:
    # 0 = top-level item, 1+ = nested, None = the line continues the previous item. Absent = every line is depth 0.
    line_depths: list[Annotated[int, Field(ge=0)] | None] | None = None

    @model_validator(mode="after")
    def _heading_has_level(self) -> "SourceBlock":
        if self.kind == "heading" and self.level is None:
            raise ValueError("heading blocks require level")
        return self

    @model_validator(mode="after")
    def _depths_match_lines(self) -> "SourceBlock":
        if self.line_depths is not None and len(self.line_depths) != len(self.text.split("\n")):
            raise ValueError("line_depths must have one entry per line of text")
        return self


def _unique_ids(blocks: list[SourceBlock]) -> list[SourceBlock]:
    ids = [b.id for b in blocks]
    if len(ids) != len(set(ids)):
        raise ValueError("source_blocks ids must be unique")
    return blocks


class PlanRequest(BaseModel):
    source_blocks: list[SourceBlock] = Field(min_length=1)
    _unique = field_validator("source_blocks")(_unique_ids)


class SectionRequest(BaseModel):
    mode: Mode
    index: int = Field(ge=0)
    title: str = ""
    source_blocks: list[SourceBlock] = Field(min_length=1)
    _unique = field_validator("source_blocks")(_unique_ids)


class PlannedSection(BaseModel):
    index: int
    title: str
    block_ids: list[str]


class PlanResponse(BaseModel):
    mode: Mode
    sections: list[PlannedSection]


def _list_markdown(block: SourceBlock) -> str:
    """
    A list block as markdown. Only depth-0 lines of an orderedList are numbered; nested lines are indented "- " bullets
    (two spaces per depth); a continuation line (depth None) joins the previous item so it is never counted as an item.
    """
    lines = block.text.split("\n")
    depths = block.line_depths or [0] * len(lines)
    out: list[str] = []
    number = 0
    for line, depth in zip(lines, depths):
        text = line.strip()
        if not text:
            continue
        # Reason: a continuation on one line keeps the item whole for the item/coverage regexes (an indented line would be its own item).
        if depth is None and out:
            out[-1] = f"{out[-1]} {text}"
            continue
        depth = min(depth or 0, MAX_LIST_DEPTH)
        if depth == 0 and block.kind == "orderedList":
            number += 1
            marker = f"{number}."
        else:
            marker = "-"
        out.append(f"{'  ' * depth}{marker} {text}")
    return "\n".join(out)


def _table_markdown(text: str) -> str:
    """A table block arrives as "a | b" lines, header first. With the same number of cells on every line it is written as a markdown table."""
    rows = [line.split(" | ") for line in text.split("\n")]
    if len(rows) < 2 or len(rows[0]) < 2 or len({len(row) for row in rows}) > 1:
        return text
    lines = ["| " + " | ".join(cell.replace("|", "\\|") for cell in row) + " |" for row in rows]
    return "\n".join([lines[0], "|" + " --- |" * len(rows[0]), *lines[1:]])


def block_markdown(block: SourceBlock) -> str:
    """A block as markdown, so the existing pipelines read the same structure the old /api/generate got."""
    if block.kind == "heading":
        return f"{'#' * block.level} {block.text}"
    if block.kind in _LIST_KINDS:
        return _list_markdown(block)
    return _table_markdown(block.text) if block.kind == "atom" else block.text


def blocks_to_markdown(blocks: list[SourceBlock]) -> str:
    return "\n\n".join(block_markdown(b) for b in blocks)


def _starts_section(block: SourceBlock) -> bool:
    return block.kind == "heading" and block.level == 2


def plan_sections(blocks: list[SourceBlock]) -> PlanResponse:
    """Split blocks into sections (no model call). Same routing as the old path: >= MIN_SECTIONS H2s, or a long text."""
    length = len(blocks_to_markdown(blocks))
    if length > MAX_INPUT_CHARS:
        raise InputTooLongError(f"Document is {length} chars (limit {MAX_INPUT_CHARS}); split it into smaller documents.")
    starts = [i for i, b in enumerate(blocks) if _starts_section(b)]
    groups: list[list[SourceBlock]]
    if len(starts) >= MIN_SECTIONS:
        groups = [blocks[: starts[0]], *(blocks[a:b] for a, b in zip(starts, [*starts[1:], len(blocks)]))]
    elif length > PSEUDO_MIN_CHARS:
        groups, size = [[]], 0
        for block in blocks:
            cost = len(block_markdown(block)) + 2
            if groups[-1] and size + cost > PSEUDO_CHUNK_CHARS:
                groups.append([])
                size = 0
            groups[-1].append(block)
            size += cost
    else:
        return PlanResponse(mode="short", sections=[PlannedSection(index=0, title="", block_ids=[b.id for b in blocks])])
    kept = [g for g in groups if g]  # an empty preamble is left out
    return PlanResponse(mode="sections", sections=[
        PlannedSection(index=n, title=g[0].text.strip() if _starts_section(g[0]) else "", block_ids=[b.id for b in g])
        for n, g in enumerate(kept)
    ])


def _finalize(components: list[A2UIComponent], index: int, blocks: list[SourceBlock]) -> list[dict]:
    """Section-scoped ids and row groups (numbered in order of first use), plus each component's source references."""
    groups: dict[str, str] = {}
    out: list[dict] = []
    for k, component in enumerate(components, 1):
        layout = dict(component.layout or {})
        if old := layout.get("group"):
            layout["group"] = groups.setdefault(old, f"s{index}-row-{len(groups) + 1}")
        out.append({
            "type": component.type,
            "id": f"s{index}-{k}",
            "props": component.props,
            **({"layout": layout} if layout else {}),
            **({"zone": component.zone} if component.zone else {}),
            "source": [r.model_dump() for r in component_refs(component, blocks)],
        })
    return out


async def _build_sections_mode(req: SectionRequest) -> list[A2UIComponent]:
    blocks = req.source_blocks
    lead = blocks[0] if blocks[0].kind == "heading" else None
    title = lead.text.strip() if lead else req.title.strip()
    level = lead.level if lead else 2
    body = blocks_to_markdown(blocks[1:] if lead else blocks)
    if len(body) > MAX_INPUT_CHARS:
        raise InputTooLongError(f"Section is {len(body)} chars (limit {MAX_INPUT_CHARS}); split it into smaller sections.")
    return await _build_section(
        title, body,
        select_fn=partial(select_components_with_llm, allow_empty=True),
        build_fn=build_a2ui_component,
        expand_fn=expand_component_specs,
        apply_fn=apply_layout_and_zone,
        semaphore=asyncio.Semaphore(MAX_CONCURRENCY),
        level=level,
        section_id=f"s{req.index}",
    )


def _between_headings(blocks: list[SourceBlock]) -> list[list[SourceBlock]]:
    parts: list[list[SourceBlock]] = [[]]
    for block in blocks:
        if block.kind == "heading":
            parts.append([])
        else:
            parts[-1].append(block)
    return [part for part in parts if part]


async def _build_short_mode(req: SectionRequest) -> list[A2UIComponent]:
    """The existing short pipeline (classify, layout, components), run on the section's text as one section."""
    markdown = blocks_to_markdown(req.source_blocks)
    if len(markdown) > MAX_INPUT_CHARS:
        raise InputTooLongError(f"Section is {len(markdown)} chars (limit {MAX_INPUT_CHARS}); split it into smaller sections.")
    state = DashboardState(markdown_content=markdown)
    await run_direct_pipeline(state)
    built = [
        clean_component(A2UIComponent(type=c["type"], id=c["id"], props=c["props"], layout=c.get("layout"), zone=c.get("zone")))
        for c in state.components
    ]
    built = drop_broken_records(add_number_cards(built, markdown), markdown)
    # Reason: the short pipeline condenses and can lose a spec it cannot build; the same coverage guard as sections mode
    # appends every source sentence no card carries (headings are added below, not guarded) and puts it in source order.
    body = blocks_to_markdown([b for b in req.source_blocks if b.kind != "heading"])
    headings = [b.text for b in req.source_blocks if b.kind == "heading"]
    # Reason: the model sees the headings for context and copies them into cards; they are shown as heading components instead.
    built = strip_heading_copies(built, headings, body)
    # Reason: a model copy with a typo (a stray letter in an Arabic word) snaps to its source sentence before coverage, as in sections mode.
    # Reason: a card the model reworded goes, as in sections mode; the coverage guard below shows the original text instead.
    built = restore_step_labels(drop_untraceable_components(snap_near_copies(built, body), body), body)
    # Reason: a card often holds a part of a paragraph; without this the whole paragraph is added back beside it.
    built = place_partial_lines(body, built)
    # Reason: one pass per heading, so a gap list never holds text from two sides of a heading.
    gap = [c for part in _between_headings(req.source_blocks) for c in coverage_components(blocks_to_markdown(part), built)]
    # Reason: the model can also show one sentence in two cards (a tldr and a headline title), with or without a gap:
    # a card whose every text piece is inside another kept card is dropped, as in sections mode.
    # Reason: lists are compared with step cards first: the repeat pass never drops a stepCard, and it would cut a list that
    # shows the whole run down to the lines the run lacks.
    built = drop_repeated_prose(drop_steps_echoed_by_lists(drop_empty_components([*built, *gap])), body)
    # Reason: the repeat pass never drops a short label, so the same short line in two whole cards is dropped here.
    built = drop_duplicate_components(built)
    # Reason: always source order, as in sections mode: headings are placed by source position (a late card shown first would pull
    # every heading to the top) and a step label is judged by its card's place.
    # Reason: step labels go last: the heading components end a run of steps.
    return strip_step_labels(name_cards(with_source_headings(order_by_source(built, body), req.source_blocks)))


def with_source_headings(components: list[A2UIComponent], blocks: list[SourceBlock]) -> list[A2UIComponent]:
    """
    Each source heading becomes a heading component, placed before the first card that shows text from a block after it.
    A card with no source text (a figure) keeps the place of the card before it. Headings after every card go last.
    """
    index = {b.id: i for i, b in enumerate(blocks)}
    pending = [
        (i, A2UIComponent(type="heading", id=f"heading-{i}", props={"text": strip_label_colon(b.text.strip()), "level": b.level}, zone="content"))
        for i, b in enumerate(blocks) if b.kind == "heading" and _fold(b.text)
    ]
    out: list[A2UIComponent] = []
    position = -1
    repeated: Counter[str] = Counter()
    for component in components:
        found = [index[r.block_id] for r in component_refs(component, blocks) if r.block_id in index]
        if not found and component.type == "statCard":
            # Reason: a number line the note has in several blocks names none of them; its first card is the first block's, and so on.
            texts = [_fold(f"{component.props['title']} {component.props['value']}"), _fold(str(component.props["title"]))]
            holders = next((h for text in texts if (h := [i for i, b in enumerate(blocks) if b.kind != "heading" and _contains(_fold(b.text), text)])), [])
            found = holders[repeated[texts[0]]:][:1] or holders[-1:]
            repeated[texts[0]] += 1
        position = min(found) if found else position
        while pending and pending[0][0] < position:
            out.append(pending.pop(0)[1])
        out.append(component)
    return [*out, *(h for _, h in pending)]


async def build_section(req: SectionRequest) -> list[dict]:
    components = await (_build_short_mode(req) if req.mode == "short" else _build_sections_mode(req))
    return _finalize(components, req.index, req.source_blocks)


async def _plan(req: PlanRequest) -> dict:
    return plan_sections(req.source_blocks).model_dump()


async def _section(req: SectionRequest) -> dict:
    return {"components": await build_section(req)}


M = TypeVar("M", PlanRequest, SectionRequest)


def _error(status: int, message: str, retryable: bool, details: list[dict] | None = None) -> JSONResponse:
    return JSONResponse({"error": message, "retryable": retryable, **({"details": details} if details else {})}, status_code=status)


async def serve(request: Request, endpoint: str, model: type[M], run: Callable[[M], Awaitable[dict]]) -> JSONResponse:
    """Parse and validate the body (4xx, not retryable), run it (5xx, retryable) and log one usage line."""
    totals, token = start_usage()
    section: int | None = None
    try:
        # Reason: the declared size is a fast path only; the cap is enforced on the bytes actually read.
        try:
            declared = int(request.headers.get("content-length") or 0)
        except ValueError:
            return _error(400, "Invalid Content-Length", False)
        if declared > MAX_BODY_BYTES:
            return _error(413, "Body too large", False)
        buffered = bytearray()
        try:
            async for chunk in request.stream():
                buffered += chunk
                if len(buffered) > MAX_BODY_BYTES:
                    return _error(413, "Body too large", False)
        except ClientDisconnect:
            return _error(400, "Request body not received", False)
        try:
            raw = json.loads(buffered)
        except (ValueError, RecursionError):
            return _error(400, "Invalid JSON body", False)
        try:
            req = model.model_validate(raw)
        except ValidationError as exc:
            details = [{"loc": [str(p) for p in e["loc"]], "msg": e["msg"]} for e in exc.errors(include_url=False, include_context=False, include_input=False)]
            return _error(422, "Invalid request", False, details)
        section = req.index if isinstance(req, SectionRequest) else None
        try:
            return JSONResponse(await run(req))
        except InputTooLongError as exc:
            return _error(422, str(exc), False)
        except Exception as exc:
            logger.exception(f"[{endpoint}] failed")
            return _error(500, str(exc), True)
    finally:
        stop_usage(token)
        log_usage(endpoint, section, totals)


async def plan_response(request: Request) -> JSONResponse:
    return await serve(request, "/generate/plan", PlanRequest, _plan)


async def section_response(request: Request) -> JSONResponse:
    return await serve(request, "/generate/section", SectionRequest, _section)
