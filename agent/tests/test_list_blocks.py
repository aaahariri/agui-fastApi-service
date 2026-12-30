"""List blocks arrive as orderedList / bulletList with line_depths: markers, nesting, steps, offsets, coverage."""

import json
import re
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

import llm_orchestrator
from generate_helpers import BODY_MARK, blk, fake_llm
from main import app
from prompts import COMPONENT_SELECTION_PROMPT
from section_api import SourceBlock, block_markdown
from section_orchestrator import SECTION_INSTRUCTIONS, extract_source_items

from test_build_robustness import build_all, shown, step_spec, step_texts

STEP_NUMBER = re.compile(r"^\s*\d+[.)]\s")


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("JEV_DISABLED", "1")
    monkeypatch.setattr(llm_orchestrator, "call_llm", fake_llm())
    with patch("main.API_KEY", ""):
        yield


def lst(kind: str, lines: list[str], depths: list[int | None] | None = None, block_id: str = "l") -> dict:
    block = blk(block_id, kind, "\n".join(lines))
    if depths is not None:
        block["line_depths"] = depths
    return block


def md(kind: str, lines: list[str], depths: list[int | None] | None = None) -> str:
    return block_markdown(SourceBlock(**lst(kind, lines, depths)))


def _post(body: dict):
    return TestClient(app).post("/generate/section", json=body)


# --- block_markdown --------------------------------------------------------------------------------

def test_ordered_list_numbers_only_depth_zero_and_nested_stay_bullets():
    out = md("orderedList", ["Sign the lease", "Order machines", "grinder", "espresso", "Hire baristas"], [0, 0, 1, 1, 0])
    assert out == "1. Sign the lease\n2. Order machines\n  - grinder\n  - espresso\n3. Hire baristas"


def test_bullet_list_depth_zero_is_a_dash_and_nested_is_indented():
    assert md("bulletList", ["Call the bank", "ask about fees", "Email Sam"], [0, 1, 0]) == "- Call the bank\n  - ask about fees\n- Email Sam"


def test_three_level_nesting_indents_by_depth():
    out = md("orderedList", ["One", "Two", "Two-a", "Two-a-i", "Three"], [0, 0, 1, 2, 0])
    assert out == "1. One\n2. Two\n  - Two-a\n    - Two-a-i\n3. Three"


def test_continuation_line_joins_the_previous_item_and_is_not_counted():
    out = md("orderedList", ["Sign the lease", "before March 15", "Hire baristas"], [0, None, 0])
    assert out == "1. Sign the lease before March 15\n2. Hire baristas"
    assert len(extract_source_items(out)) == 2


def test_continuation_of_a_nested_item_stays_on_that_nested_line():
    out = md("orderedList", ["Order machines", "grinder", "burr type", "Hire"], [0, 1, None, 0])
    assert out == "1. Order machines\n  - grinder burr type\n2. Hire"


def test_list_without_line_depths_treats_every_line_as_depth_zero():
    assert md("orderedList", ["أول", "ثان"]) == "1. أول\n2. ثان"
    assert md("bulletList", ["a b", "c d"]) == "- a b\n- c d"


def test_arabic_ordered_list_with_nesting_has_latin_markers_and_no_source_markers():
    out = md("orderedList", ["وقّع عقد الإيجار", "اطلب الماكينة", "المطحنة", "وظّف موظفين"], [0, 0, 1, 0])
    assert out == "1. وقّع عقد الإيجار\n2. اطلب الماكينة\n  - المطحنة\n3. وظّف موظفين"


def test_line_depths_must_have_one_entry_per_line():
    with pytest.raises(ValueError):
        SourceBlock(**lst("orderedList", ["a", "b"], [0]))


# --- step cards: nested content stays inside the parent step -----------------------------------------

STEPS = ["Sign the lease for the kiosk location by March 15.", "Order the espresso machine and grinders.", "Hire and train two baristas in April."]
NESTED = ["Choose a two-group machine.", "Ask the supplier for a service contract."]
ORDERED_LINES = [STEPS[0], STEPS[1], *NESTED, STEPS[2]]
ORDERED_DEPTHS = [0, 0, 1, 1, 0]


def _step_cards_llm():
    """What the prompt asks of the model: one stepCard per numbered item, nested bullets in `description`, no markers."""
    async def _fake(prompt: str, system_prompt: str = "", max_tokens: int = 4000, temperature: float = 0.7, model: str | None = None) -> str:
        if BODY_MARK in prompt:
            return json.dumps({"components": [
                {"component_type": "stepCard", "zone": "content", "priority": "high", "props": {"title": STEPS[0], "width_hint": "full"}},
                {"component_type": "stepCard", "zone": "content", "priority": "high", "props": {"title": STEPS[1], "description": "\n".join(NESTED), "width_hint": "full"}},
                {"component_type": "stepCard", "zone": "content", "priority": "high", "props": {"title": STEPS[2], "width_hint": "full"}},
            ]})
        return json.dumps({"layout_type": "summary_layout", "confidence": 0.9, "reasoning": "test"})

    return _fake


@pytest.mark.parametrize("mode", ["short", "sections"])
def test_ordered_list_gives_marker_free_step_cards_with_offsets_and_nested_bullets_inside_step_two(mode):
    block = lst("orderedList", ORDERED_LINES, ORDERED_DEPTHS)
    blocks = [blk("h", "heading", "Plan", 2), block] if mode == "sections" else [block]
    with patch.object(llm_orchestrator, "call_llm", _step_cards_llm()):
        components = _post({"mode": mode, "index": 0, "title": "Plan", "source_blocks": blocks}).json()["components"]
    steps = [c for c in components if c["type"] == "stepCard"]
    assert [c["props"]["title"] for c in steps] == STEPS  # exactly 3 cards, no "1." markers
    assert steps[1]["props"]["description"] == "\n".join(NESTED)
    assert not steps[0]["props"].get("description") and not steps[2]["props"].get("description")
    text = block["text"]
    for card in steps:
        refs = card["source"]
        assert refs and all(r["block_id"] == "l" and r["start"] is not None for r in refs)
    assert text[steps[0]["source"][0]["start"]:steps[0]["source"][0]["end"]] == STEPS[0]
    # step 2: title + nested lines are contiguous in block.text, so the two ranges join into one
    assert [text[r["start"]:r["end"]] for r in steps[1]["source"]] == [f"{STEPS[1]}\n" + "\n".join(NESTED)]
    # nothing lost, nothing repeated, no extra cards
    assert all(sum(str(c["props"]).count(t) for c in components) == 1 for t in [*STEPS, *NESTED])
    assert [c["type"] for c in components] == ["stepCard"] * 3 if mode == "short" else True


def test_arabic_ordered_list_offsets_are_utf16_into_block_text():
    lines = ["وقّع عقد الإيجار للموقع قبل نهاية الشهر.", "اطلب ماكينة الإسبريسو والمطاحن من المورد."]
    block = lst("orderedList", lines, [0, 0])

    async def _fake(prompt: str, system_prompt: str = "", max_tokens: int = 4000, temperature: float = 0.7, model: str | None = None) -> str:
        if BODY_MARK in prompt:
            return json.dumps({"components": [
                {"component_type": "stepCard", "zone": "content", "priority": "high", "props": {"title": t}} for t in lines]})
        return json.dumps({"layout_type": "summary_layout", "confidence": 0.9, "reasoning": "test"})

    with patch.object(llm_orchestrator, "call_llm", _fake):
        components = _post({"mode": "short", "index": 0, "title": "", "source_blocks": [block]}).json()["components"]
    cards = [c for c in components if c["type"] == "stepCard"]
    assert [c["props"]["title"] for c in cards] == lines
    utf16 = block["text"].encode("utf-16-le")
    spans = [(r["start"], r["end"]) for c in cards for r in c["source"]]
    assert [utf16[2 * s:2 * e].decode("utf-16-le") for s, e in spans] == lines


def test_batched_step_card_text_with_nested_bullets_keeps_them_in_the_parent_description():
    text = md("orderedList", ORDERED_LINES, ORDERED_DEPTHS)
    built = build_all(step_spec(text=text), source=text)
    assert step_texts(built) == [(1, STEPS[0]), (2, STEPS[1]), (3, STEPS[2])] and len(built) == 3
    assert built[1].props["description"] == "\n".join(NESTED)
    assert sum(shown(built).count(t) for t in NESTED) == 2  # each nested line once


def test_three_level_nesting_stays_inside_the_top_level_step():
    text = md("orderedList", ["First step here.", "Second step here.", "child one", "grandchild one", "Third step here."], [0, 0, 1, 2, 0])
    built = build_all(step_spec(text=text), source=text)
    assert [c.props["title"] for c in built] == ["First step here.", "Second step here.", "Third step here."]
    assert built[1].props["description"] == "child one\ngrandchild one"


def test_continuation_line_is_part_of_its_step_not_a_step():
    text = md("orderedList", ["Sign the lease", "before March 15", "Hire baristas"], [0, None, 0])
    built = build_all(step_spec(text=text), source=text)
    assert [c.props["title"] for c in built] == ["Sign the lease before March 15", "Hire baristas"]


def test_english_and_arabic_nested_lists_split_the_same_way():
    text = md("orderedList", ["وقّع العقد", "اطلب الماكينة", "ماكينة بمجموعتين", "وظّف موظفين"], [0, 0, 1, 0])
    built = build_all(step_spec(text=text), source=text)
    assert [c.props["title"] for c in built] == ["وقّع العقد", "اطلب الماكينة", "وظّف موظفين"]
    assert built[1].props["description"] == "ماكينة بمجموعتين"


# --- bullet lists of to-dos are not steps ------------------------------------------------------------

def test_bullet_list_markdown_carries_no_numbers_so_the_step_rule_cannot_see_an_ordered_list():
    out = md("bulletList", ["Call the bank about fees.", "Email Sam the draft.", "Book the venue."], [0, 0, 0])
    assert not any(STEP_NUMBER.match(ln) for ln in out.splitlines())


@pytest.mark.parametrize("prompt", [SECTION_INSTRUCTIONS, COMPONENT_SELECTION_PROMPT])
def test_prompts_say_bullet_lists_and_todos_are_never_step_cards(prompt):
    assert re.search(r"bullet.{0,40}(never|not).{0,30}step", prompt, re.IGNORECASE | re.DOTALL)
    assert "to-dos" in prompt


@pytest.mark.parametrize("prompt", [SECTION_INSTRUCTIONS, COMPONENT_SELECTION_PROMPT])
def test_prompts_put_nested_lines_inside_the_parent_step(prompt):
    assert re.search(r"nested.{0,80}description", prompt, re.IGNORECASE | re.DOTALL)


# --- coverage: a dropped list item is restored on its own, in source order --------------------------

def _drops_item_two_llm():
    async def _fake(prompt: str, system_prompt: str = "", max_tokens: int = 4000, temperature: float = 0.7, model: str | None = None) -> str:
        if BODY_MARK in prompt:
            return json.dumps({"components": [
                {"component_type": "stepCard", "zone": "content", "priority": "high", "props": {"title": STEPS[0]}},
                {"component_type": "stepCard", "zone": "content", "priority": "high", "props": {"title": STEPS[2]}},
            ]})
        return json.dumps({"layout_type": "summary_layout", "confidence": 0.9, "reasoning": "test"})

    return _fake


@pytest.mark.parametrize("mode", ["short", "sections"])
def test_dropped_list_item_is_restored_on_its_own_in_source_order(mode):
    block = lst("orderedList", STEPS, [0, 0, 0])
    blocks = [blk("h", "heading", "Plan", 2), block] if mode == "sections" else [block]
    with patch.object(llm_orchestrator, "call_llm", _drops_item_two_llm()):
        components = _post({"mode": mode, "index": 0, "title": "Plan", "source_blocks": blocks}).json()["components"]
    texts = [str(c["props"]) for c in components]
    assert [any(s in t for t in texts) for s in STEPS] == [True, True, True]
    restored = [c for c in components if STEPS[1] in str(c["props"])]
    assert len(restored) == 1 and restored[0]["type"] == "bulletList"
    assert STEPS[0] not in str(restored[0]["props"]) and STEPS[2] not in str(restored[0]["props"])
    order = [next(i for i, t in enumerate(texts) if s in t) for s in STEPS]
    assert order == sorted(order)


def test_nested_lines_count_as_their_own_items_for_coverage():
    items = extract_source_items(md("orderedList", ORDERED_LINES, ORDERED_DEPTHS))
    assert [t for _, t in items] == ORDERED_LINES


def test_an_absurd_list_depth_does_not_blow_up_the_text():
    from section_api import MAX_LIST_DEPTH, SourceBlock, blocks_to_markdown
    block = SourceBlock(id="l", kind="bulletList", text="top\ndeep", line_depths=[0, 100_000])
    assert blocks_to_markdown([block]) == f"- top\n{'  ' * MAX_LIST_DEPTH}- deep"
