"""Shared builders and a fake model for the /generate/plan and /generate/section tests."""

import json
from typing import Any

BODY_MARK = "## Actual Document Content (use this to populate component props)"
END_MARK = "CRITICAL: You must generate components"


def blk(block_id: str, kind: str, text: str, level: int | None = None) -> dict[str, Any]:
    block: dict[str, Any] = {"id": block_id, "kind": kind, "text": text}
    if level is not None:
        block["level"] = level
    return block


def para(n: int, i: int) -> str:
    return f"Paragraph {i} of section {n} holds enough plain words to count as prose."


def doc_blocks(sections: int = 5, preamble: bool = True) -> list[dict[str, Any]]:
    """An H1 title, one preamble paragraph, then `sections` H2 sections of two paragraphs each."""
    blocks: list[dict[str, Any]] = []
    if preamble:
        blocks += [blk("h1", "heading", "Report", 1), blk("pre", "paragraph", "Preamble paragraph sits before every section.")]
    for n in range(1, sections + 1):
        blocks += [blk(f"h{n}-2", "heading", f"Section {n}", 2), blk(f"p{n}a", "paragraph", para(n, 1)), blk(f"p{n}b", "paragraph", para(n, 2))]
    return blocks


def callout_specs(prompt: str) -> list[dict[str, Any]]:
    """One calloutCard per prose line of the document part of a component-selection prompt (text copied word for word)."""
    body = prompt.split(BODY_MARK, 1)[1].split(END_MARK, 1)[0]
    lines = [ln.strip() for ln in body.splitlines()]
    return [
        {"component_type": "calloutCard", "zone": "insights", "priority": "high", "props": {"title": "", "content": ln}}
        for ln in lines if ln and not ln.startswith(("#", "|"))
    ]


def fake_llm(extra_specs: list[dict[str, Any]] | None = None, calls: list[str] | None = None):
    """A call_llm replacement: layout call -> a fixed layout; component call -> callouts copying the document lines."""

    async def _fake(prompt: str, system_prompt: str = "", max_tokens: int = 4000, temperature: float = 0.7, model: str | None = None) -> str:
        if calls is not None:
            calls.append("components" if BODY_MARK in prompt else "other")
        if BODY_MARK in prompt:
            return json.dumps({"components": [*callout_specs(prompt), *(extra_specs or [])]})
        return json.dumps({"layout_type": "summary_layout", "confidence": 0.9, "reasoning": "test"})

    return _fake
