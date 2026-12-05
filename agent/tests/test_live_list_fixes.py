"""Fixes found in the first live run of list blocks: marker-free step descriptions, invisible characters from the model."""

import json
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

import llm_orchestrator
from generate_helpers import BODY_MARK, blk, fake_llm
from llm_orchestrator import build_a2ui_component
from main import app

ANALYSIS = {"source_text": ""}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("JEV_DISABLED", "1")
    monkeypatch.setattr(llm_orchestrator, "call_llm", fake_llm())
    with patch("main.API_KEY", ""):
        yield


def _post(body: dict):
    return TestClient(app).post("/generate/section", json=body)


def _llm(components: list[dict]):
    async def _fake(prompt: str, system_prompt: str = "", max_tokens: int = 4000, temperature: float = 0.7, model: str | None = None) -> str:
        if BODY_MARK in prompt:
            return json.dumps({"components": components})
        return json.dumps({"layout_type": "summary_layout", "confidence": 0.9, "reasoning": "test"})

    return _fake


# --- 1. step descriptions are plain text lines: no "- " markers, no indentation ----------------------

@pytest.mark.parametrize("description, expected", [
    ("- Get three supplier quotes first.\n- Check the warranty covers on-site repair.", "Get three supplier quotes first.\nCheck the warranty covers on-site repair."),
    ("  - indented one\n    - deeper one\n* star one\n• dot one", "indented one\ndeeper one\nstar one\ndot one"),
    ("- طلب ثلاثة عروض أسعار.\n- التأكد من الضمان.", "طلب ثلاثة عروض أسعار.\nالتأكد من الضمان."),
    ("Plain detail with a - dash inside.", "Plain detail with a - dash inside."),
])
def test_step_card_description_is_marker_free_one_item_per_line(description, expected):
    card = build_a2ui_component({"component_type": "stepCard", "props": {"title": "Buy the machine.", "description": description}}, ANALYSIS)
    assert card is not None and card.props["description"] == expected


def test_step_description_with_markers_from_the_model_reaches_the_response_marker_free():
    lines = ["Buy the espresso machine and grinders.", "Get three supplier quotes first.", "Check the warranty covers on-site repair."]
    block = {**blk("l", "orderedList", "\n".join(lines)), "line_depths": [0, 1, 1]}
    specs = [{"component_type": "stepCard", "zone": "content", "props": {"title": lines[0], "description": f"- {lines[1]}\n- {lines[2]}"}}]
    with patch.object(llm_orchestrator, "call_llm", _llm(specs)):
        components = _post({"mode": "short", "index": 0, "title": "", "source_blocks": [block]}).json()["components"]
    assert [c["props"]["description"] for c in components if c["type"] == "stepCard"] == [f"{lines[1]}\n{lines[2]}"]


# --- 2. invisible characters in model text -----------------------------------------------------------

ZWSP = "​"


def test_zero_width_characters_are_stripped_from_every_string_prop_but_joiners_stay():
    spec = {"component_type": "keyTakeaways", "props": {"title": f"a{ZWSP}b", "items": [f"x⁠y﻿z {ZWSP}", "keep‌this‍joiner"]}}
    card = build_a2ui_component(spec, ANALYSIS)
    assert card is not None
    assert card.props["items"] == ["xyz ", "keep‌this‍joiner"] or card.props["items"] == ["xyz", "keep‌this‍joiner"]
    assert not any(c in json.dumps(card.props, ensure_ascii=False) for c in (ZWSP, "⁠", "﻿"))


def test_zwsp_split_copy_of_a_source_sentence_is_the_same_sentence_no_duplicate_no_restore():
    sentence = "سترسل سارة بريداً إلى المالك بخصوص المواقف."
    broken = sentence.replace("ستر", f"ستر{ZWSP}{ZWSP}", 1)
    other = "سيعد عمر قائمة أسبوع الافتتاح."
    block = {**blk("l", "bulletList", f"{sentence}\n{other}"), "line_depths": [0, 0]}
    specs = [
        {"component_type": "bulletList", "zone": "content", "props": {"text": broken}},
        {"component_type": "bulletList", "zone": "content", "props": {"text": other}},
    ]
    with patch.object(llm_orchestrator, "call_llm", _llm(specs)):
        components = _post({"mode": "short", "index": 0, "title": "", "source_blocks": [block]}).json()["components"]
    text = json.dumps(components, ensure_ascii=False)
    assert text.count(sentence) == 1 and ZWSP not in text and "\\u200b" not in text
    assert [c["type"] for c in components] == ["bulletList", "bulletList"]
