"""A model copy with a character or two wrong snaps to the exact source sentence (no garbled twin, no restore)."""

import json
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

import llm_orchestrator
from a2ui_generator import A2UIComponent
from generate_helpers import BODY_MARK, blk, fake_llm
from main import app
from section_orchestrator import snap_near_copies

AR = "سترسل سارة بريداً إلى المالك بخصوص المواقف."
AR_OTHER = "سيعد عمر قائمة أسبوع الافتتاح."
EN = "We expect around 180 cups a day in the first three months."
EN_OTHER = "Break-even is expected in month nine at roughly 230 cups a day."


def _callout(content: str) -> A2UIComponent:
    return A2UIComponent(type="calloutCard", id="c", props={"title": "", "content": content})


def _snap(content: str, body: str) -> str:
    return snap_near_copies([_callout(content)], body)[0].props["content"]


def test_latin_letter_inside_an_arabic_word_snaps_to_the_source():
    assert _snap("سترMسل سارة بريداً إلى المالك بخصوص المواقف.", f"{AR}\n{AR_OTHER}") == AR


def test_zero_width_split_copy_snaps_to_the_source():
    assert _snap("ستر​​سل سارة بريداً إلى المالك بخصوص المواقف.", f"{AR}\n{AR_OTHER}") == AR


def test_english_typo_snaps():
    assert _snap("We expect arround 180 cups a day in the first three months.", f"{EN}\n{EN_OTHER}") == EN


def test_a_one_character_number_change_snaps_because_the_source_is_the_truth():
    assert _snap("We expect around 160 cups a day in the first three months.", f"{EN}\n{EN_OTHER}") == EN


def test_two_edits_snap_three_do_not():
    assert _snap("We expect arround 180 cups a day in the first three monthz.", EN) == EN
    three = "We expect arround 180 cups a day in the first three monthz!x"
    assert _snap(three, EN) == three


def test_reworded_or_condensed_text_is_untouched():
    reworded = "About 180 daily cups are expected during the opening quarter."
    assert _snap(reworded, f"{EN}\n{EN_OTHER}") == reworded


def test_a_short_piece_never_snaps():
    label = A2UIComponent(type="calloutCard", id="c", props={"title": "Break-evn", "content": ""})
    assert snap_near_copies([label], "Break-even")[0].props["title"] == "Break-evn"


def test_a_verbatim_piece_is_left_alone():
    assert _snap(EN, f"{EN}\n{EN_OTHER}") == EN


def test_two_equally_near_source_sentences_are_ambiguous_and_untouched():
    body = "Revenue grew 10 percent in the north region.\nRevenue grew 20 percent in the north region."
    piece = "Revenue grew 30 percent in the north region."
    assert _snap(piece, body) == piece


def test_each_line_of_a_multi_line_text_snaps_on_its_own():
    body = "Get three supplier quotes first.\nCheck the warranty covers on-site repair."
    step = A2UIComponent(type="stepCard", id="s", props={"title": "Buy it.", "description": "Get three suplier quotes first.\nCheck the warranty covers on-site repair."})
    assert snap_near_copies([step], body)[0].props["description"] == body


def test_items_of_a_list_snap_one_by_one():
    comp = A2UIComponent(type="keyTakeaways", id="k", props={"title": "", "items": ["We expect arround 180 cups a day in the first three months.", EN_OTHER]})
    assert snap_near_copies([comp], f"{EN}\n{EN_OTHER}")[0].props["items"] == [EN, EN_OTHER]


# --- end to end: no garbled twin, in both modes --------------------------------------------------------

@pytest.fixture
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


@pytest.mark.parametrize("mode", ["short", "sections"])
@pytest.mark.usefixtures("_env")
def test_corrupted_copy_shows_once_as_the_exact_source_sentence(mode):
    garbled = "سترMسل سارة بريداً إلى المالك بخصوص المواقف."
    block = {**blk("l", "bulletList", f"{AR}\n{AR_OTHER}"), "line_depths": [0, 0]}
    blocks = [blk("h", "heading", "خطة", 2), block] if mode == "sections" else [block]
    specs = [
        {"component_type": "bulletList", "zone": "content", "props": {"text": garbled}},
        {"component_type": "bulletList", "zone": "content", "props": {"text": AR_OTHER}},
    ]
    with patch.object(llm_orchestrator, "call_llm", _llm(specs)):
        components = TestClient(app).post("/generate/section", json={"mode": mode, "index": 0, "title": "خطة", "source_blocks": blocks}).json()["components"]
    body = [c for c in components if c["type"] != "heading"]
    text = json.dumps(body, ensure_ascii=False)
    assert text.count(AR) == 1
    assert "سترM" not in text
    assert [c["type"] for c in body] == ["bulletList", "bulletList"]


# --- diacritics the author never wrote (or wrote and the model dropped) --------------------------------

@pytest.mark.parametrize("mark", ["ِ", "ُ"], ids=["kasra", "damma"])
def test_a_vowel_mark_added_by_the_model_snaps_back_to_the_source(mark):
    assert _snap(AR.replace("ستر", f"ستر{mark}", 1), f"{AR}\n{AR_OTHER}") == AR


def test_diacritics_the_model_dropped_snap_back_to_the_source_with_diacritics():
    source = "سَتُرْسِلُ سَارَةُ بَرِيداً إِلَى المَالِكِ بِخُصُوصِ المَوَاقِفِ."
    assert _snap(source.translate({ord(c): None for c in "ًٌٍَُِّْ"}), f"{source}\n{AR_OTHER}") == source


def test_a_text_that_is_in_the_source_with_its_own_diacritics_is_left_alone():
    source = "سَتُرْسِلُ سَارَةُ بَرِيداً إِلَى المَالِكِ بِخُصُوصِ المَوَاقِفِ."
    assert _snap(source, source) == source


def test_a_short_piece_with_added_diacritics_does_not_snap():
    label = A2UIComponent(type="calloutCard", id="c", props={"title": "سترِسل", "content": ""})
    assert snap_near_copies([label], "سترسل")[0].props["title"] == "سترِسل"


def test_a_title_keeps_no_colon_when_the_source_label_has_one():
    long_label = "Expected monthly sales volume range"
    comp = A2UIComponent(type="calloutCard", id="c", props={"title": long_label, "content": ""})
    assert snap_near_copies([comp], f"{long_label}:")[0].props["title"] == long_label
