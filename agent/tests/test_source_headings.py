"""Short mode: source headings are shown as heading components, in source order, and never as card text (enforced in code)."""

import json
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

import llm_orchestrator
from a2ui_generator import A2UIComponent
from generate_helpers import BODY_MARK, blk, fake_llm
from main import app
from section_orchestrator import strip_heading_copies

INTRO = "We are opening a specialty coffee kiosk in central Riyadh in the first quarter."
STEPS = ["Sign the kiosk lease before 15 March.", "Buy the espresso machine and grinders.", "Hire two baristas."]
TODOS = ["Order cups and lids.", "Set up the card reader."]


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


def _blocks(h1: str = "Launch plan", h2: str = "Opening checklist") -> list[dict]:
    return [
        blk("p1", "paragraph", INTRO),
        blk("h1", "heading", h1, level=2),
        {**blk("l1", "orderedList", "\n".join(STEPS)), "line_depths": [0, 0, 0]},
        blk("h2", "heading", h2, level=2),
        {**blk("l2", "bulletList", "\n".join(TODOS)), "line_depths": [0, 0]},
    ]


def _convert(specs: list[dict], blocks: list[dict]) -> list[dict]:
    with patch.object(llm_orchestrator, "call_llm", _llm(specs)):
        response = TestClient(app).post("/generate/section", json={"mode": "short", "index": 0, "title": "", "source_blocks": blocks})
    assert response.status_code == 200, response.text
    return response.json()["components"]


def _card_texts(components: list[dict]) -> list[str]:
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


# Live shapes: the model put "Launch plan" in a headlineCard and "Opening checklist" as a callout / list title.
LIVE_SPECS = [
    {"component_type": "headlineCard", "zone": "hero", "props": {"title": "Launch plan", "summary": ""}},
    {"component_type": "tldr", "zone": "content", "props": {"summary": INTRO}},
    *[{"component_type": "stepCard", "zone": "content", "props": {"title": s, "description": ""}} for s in STEPS],
    {"component_type": "keyTakeaways", "zone": "content", "props": {"title": "Opening checklist:", "items": TODOS}},
]


def test_headings_are_heading_components_in_source_order_and_never_card_text():
    components = _convert(LIVE_SPECS, _blocks())
    headings = [(c["props"]["text"], c["props"]["level"]) for c in components if c["type"] == "heading"]
    assert headings == [("Launch plan", 2), ("Opening checklist", 2)]
    texts = _card_texts(components)
    assert "Launch plan" not in texts and not any(t.rstrip(":") == "Opening checklist" for t in texts)
    # Each heading sits before the cards that show the text under it, and after the cards before it.
    order = [c["props"]["text"] if c["type"] == "heading" else c["type"] for c in components]
    assert order.index("Launch plan") < order.index("stepCard") < order.index("Opening checklist") < order.index("keyTakeaways")
    assert order.index("tldr") < order.index("Launch plan")


def test_heading_component_carries_its_source_ref():
    components = _convert(LIVE_SPECS, _blocks())
    refs = {c["props"]["text"]: [r["block_id"] for r in c["source"]] for c in components if c["type"] == "heading"}
    assert refs == {"Launch plan": ["h1"], "Opening checklist": ["h2"]}


def test_arabic_heading_copy_with_added_diacritics_is_still_stripped():
    specs = [{"component_type": "calloutCard", "zone": "content", "props": {"title": "خُطَّةُ الإطلاق", "content": INTRO}}]
    components = _convert(specs, _blocks(h1="خطة الإطلاق"))
    assert [c["props"]["text"] for c in components if c["type"] == "heading"] == ["خطة الإطلاق", "Opening checklist"]
    callouts = [c for c in components if c["type"] == "calloutCard"]
    assert callouts and callouts[0]["props"]["title"] == "" and callouts[0]["props"]["content"] == INTRO


def test_every_source_sentence_is_still_shown_once_headings_are_stripped():
    components = _convert(LIVE_SPECS, _blocks())
    texts = _card_texts(components)
    for sentence in [INTRO, *STEPS, *TODOS]:
        assert sentence in texts


# --- the guard on its own -------------------------------------------------------------------------------

def test_strip_removes_whole_field_list_item_and_single_line_copies_only():
    cards = [
        A2UIComponent(type="headlineCard", id="a", props={"title": "Launch Plan", "summary": ""}),
        A2UIComponent(type="keyTakeaways", id="b", props={"title": "Tips", "items": ["Launch plan", "Order cups and lids."]}),
        A2UIComponent(type="calloutCard", id="c", props={"title": "", "content": "Launch plan\nThe launch plan starts in March."}),
        A2UIComponent(type="heading", id="h", props={"text": "Launch plan", "level": 2}),
    ]
    out = strip_heading_copies(cards, ["Launch plan"])
    assert [c.id for c in out] == ["b", "c", "h"]  # the headline held only the heading: dropped
    assert out[0].props["items"] == ["Order cups and lids."]
    assert out[1].props["content"] == "The launch plan starts in March."  # a sentence that merely mentions it stays
    assert out[2].props["text"] == "Launch plan"  # heading components are never touched


def test_strip_with_no_headings_changes_nothing():
    cards = [A2UIComponent(type="calloutCard", id="c", props={"title": "Launch plan", "content": INTRO})]
    assert strip_heading_copies(cards, []) == cards


# --- review fixes: order, tables, legitimate text equal to a heading, blank headings ----------------------

def test_headings_stay_in_place_when_the_model_puts_a_late_card_first_and_coverage_adds_nothing():
    specs = [
        {"component_type": "keyTakeaways", "zone": "hero", "props": {"title": "", "items": TODOS}},
        {"component_type": "tldr", "zone": "content", "props": {"summary": INTRO}},
        *[{"component_type": "stepCard", "zone": "content", "props": {"title": s, "description": ""}} for s in STEPS],
    ]
    components = _convert(specs, _blocks())
    order = [c["props"]["text"] if c["type"] == "heading" else c["type"] for c in components]
    assert order == ["tldr", "Launch plan", "stepCard", "stepCard", "stepCard", "Opening checklist", "keyTakeaways"]


def test_table_cells_equal_to_a_heading_are_kept_in_place():
    table = A2UIComponent(type="dataTable", id="t", props={"headers": ["Plan", "Pricing"], "rows": [["Basic", "Pricing"], ["Pro", "99"]]})
    out = strip_heading_copies([table], ["Pricing"])
    assert out[0].props == {"headers": ["Plan", "Pricing"], "rows": [["Basic", "Pricing"], ["Pro", "99"]]}


def test_text_that_is_also_a_body_line_or_a_value_is_not_stripped():
    stat = A2UIComponent(type="statCard", id="s", props={"title": "Year", "value": "2025", "label": "launch year"})
    items = A2UIComponent(type="keyTakeaways", id="k", props={"title": "", "items": ["Launch plan", "Order cups and lids."]})
    out = strip_heading_copies([stat, items], ["2025", "Launch plan"], body="Launch plan\n\nOrder cups and lids.")
    assert out[0].props["value"] == "2025"
    assert out[1].props["items"] == ["Launch plan", "Order cups and lids."]  # "Launch plan" is also a body line


def test_blank_heading_emits_no_heading_component():
    blocks = [blk("h0", "heading", "  ", level=2), blk("p1", "paragraph", INTRO)]
    components = _convert([{"component_type": "tldr", "zone": "content", "props": {"summary": INTRO}}], blocks)
    assert [c["type"] for c in components] == ["tldr"]
