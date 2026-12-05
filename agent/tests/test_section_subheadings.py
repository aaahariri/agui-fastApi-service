"""Sections mode: headings inside a section (sub-headings, or any heading inside a pseudo-chunk) are heading components in
source order and never card text, as in short mode."""

import json
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

import llm_orchestrator
from generate_helpers import BODY_MARK, blk, fake_llm
from main import app
from section_orchestrator import SECTION_INSTRUCTIONS

STAT = "Riyadh office workers buy an average of two coffees a day near their workplace."
CUSTOMERS = ["Office workers in the King Fahd Road towers.", "University students on weekday mornings.", "Delivery drivers between shifts."]
COMPETE = "Three chains operate within 500 metres, but none offers single-origin beans."


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("JEV_DISABLED", "1")
    monkeypatch.setattr(llm_orchestrator, "call_llm", fake_llm())
    with patch("main.API_KEY", ""):
        yield


def _llm(components: list[dict]):
    async def _fake(prompt: str, system_prompt: str = "", max_tokens: int = 4000, temperature: float = 0.7, model: str | None = None) -> str:
        if BODY_MARK in prompt:
            return json.dumps({"components": components})
        return json.dumps({"layout_type": "summary_layout", "confidence": 0.9, "reasoning": "test"})

    return _fake


def _market(h3a: str = "Target customers", h3b: str = "Competitors") -> list[dict]:
    return [
        blk("s1", "heading", "Market", level=2),
        blk("p1", "paragraph", STAT),
        blk("s1a", "heading", h3a, level=3),
        {**blk("u1", "bulletList", "\n".join(CUSTOMERS)), "line_depths": [0, 0, 0]},
        blk("s1b", "heading", h3b, level=3),
        blk("p2", "paragraph", COMPETE),
    ]


def _convert(specs: list[dict], blocks: list[dict], title: str = "Market") -> list[dict]:
    with patch.object(llm_orchestrator, "call_llm", _llm(specs)):
        response = TestClient(app).post("/generate/section", json={"mode": "sections", "index": 1, "title": title, "source_blocks": blocks})
    assert response.status_code == 200, response.text
    return response.json()["components"]


def _outline(components: list[dict]) -> list[str]:
    return [f"h{c['props']['level']}:{c['props']['text']}" if c["type"] == "heading" else c["type"] for c in components]


def _card_lines(components: list[dict]) -> list[str]:
    out: list[str] = []

    def walk(value):
        if isinstance(value, str):
            out.extend(line.strip() for line in value.split("\n"))
        elif isinstance(value, list):
            for v in value:
                walk(v)
        elif isinstance(value, dict):
            for v in value.values():
                walk(v)

    for c in components:
        if c["type"] != "heading":
            walk(c["props"])
    return out


# Live shape (out6-long.json): the H3s became a title-only headlineCard and a callout title.
LIVE = [
    {"component_type": "statCard", "zone": "content", "props": {"title": STAT, "value": "two coffees a day", "label": ""}},
    {"component_type": "headlineCard", "zone": "content", "props": {"title": "Target customers", "summary": ""}},
    {"component_type": "keyTakeaways", "zone": "content", "props": {"title": "", "items": CUSTOMERS}},
    {"component_type": "calloutCard", "zone": "content", "props": {"title": "Competitors", "content": COMPETE}},
]


def test_sub_headings_are_level_3_headings_in_source_order_and_never_card_text():
    components = _convert(LIVE, _market())
    outline = _outline(components)
    assert [o for o in outline if o.startswith("h")] == ["h2:Market", "h3:Target customers", "h3:Competitors"]
    assert outline.index("h2:Market") < outline.index("statCard") < outline.index("h3:Target customers") \
        < outline.index("keyTakeaways") < outline.index("h3:Competitors") < outline.index("calloutCard")
    lines = _card_lines(components)
    assert "Target customers" not in lines and "Competitors" not in lines
    for sentence in [STAT, *CUSTOMERS, COMPETE]:
        assert sentence in lines


def test_a_sub_heading_the_model_left_out_is_a_heading_not_a_gap_filled_card():
    specs = [s for s in LIVE if s["component_type"] != "headlineCard"]
    components = _convert(specs, _market())
    assert "h3:Target customers" in _outline(components)
    assert "Target customers" not in _card_lines(components)


def test_arabic_sub_heading_with_added_diacritics_is_stripped():
    specs = [{**LIVE[0]}, {"component_type": "calloutCard", "zone": "content", "props": {"title": "المُنافِسون", "content": COMPETE}}]
    components = _convert(specs, _market(h3b="المنافسون"))
    assert "h3:المنافسون" in _outline(components)
    assert "المُنافِسون" not in _card_lines(components)


def test_heading_inside_a_pseudo_chunk_is_a_heading_in_source_order():
    blocks = [blk("p1", "paragraph", STAT), blk("h", "heading", "Competitors", level=2), blk("p2", "paragraph", COMPETE)]
    specs = [
        {"component_type": "tldr", "zone": "content", "props": {"summary": STAT}},
        {"component_type": "calloutCard", "zone": "content", "props": {"title": "Competitors", "content": COMPETE}},
    ]
    outline = _outline(_convert(specs, blocks, title=""))
    assert outline.index("tldr") < outline.index("h2:Competitors") < outline.index("calloutCard")


def test_section_prompt_does_not_tell_the_model_to_turn_headings_into_titles():
    assert "not a markdown heading" in SECTION_INSTRUCTIONS


def test_heading_pattern_is_linear_on_a_long_line_of_spaces():
    import time

    from section_orchestrator import _MD_HEADING_RE

    line = "# a" + " " * 20000 + "b" + " " * 20000 + "\n"
    start = time.perf_counter()
    found = [m.group(2) for m in _MD_HEADING_RE.finditer(line * 2)]
    assert time.perf_counter() - start < 0.5
    assert [f.strip() for f in found] == ["a" + " " * 20000 + "b"] * 2
