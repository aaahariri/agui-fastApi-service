"""POST /generate/short: shorter text per component, checked in code; a failed check means no short for that block."""

import asyncio
import json
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

import llm_orchestrator
import short_api
from main import app
from short_api import (
    check_field,
    check_figures,
    check_form,
    check_latin_tokens,
    check_length,
    check_numbers,
    check_script,
    visible_length,
)

AR_FULL = "ارتفعت مبيعات الشركة في السوق السعودي بنسبة ٢٥٪ خلال عام ٢٠٢٥ بعد إطلاق منصة OpenAI الجديدة وتوسيع فريق المبيعات في الرياض وجدة"
EN_FULL = "Revenue in the Saudi market grew 25% during 2025 after the new OpenAI platform launched and the sales team expanded in Riyadh and Jeddah"


# ---------- pure validators ----------

def test_visible_length_ignores_tashkeel_and_tatweel():
    assert visible_length("مُحَمَّد") == visible_length("محمد") == 4
    assert visible_length("مـــحمد") == 4
    assert visible_length("  a   b  ") == 3


def test_length_counts_after_stripping_tashkeel():
    full = "ب" * 100
    # 40 letters with a tashkeel mark each: 80 code points, 40 visible.
    short = "بَ" * 40
    assert len(short) == 80
    assert check_length(short, full, budget=40) is None
    assert check_length(short, full, budget=30) is not None


def test_length_must_be_at_least_15_percent_shorter():
    full = "x" * 100
    assert check_length("x" * 85, full, budget=200) is None
    assert check_length("x" * 86, full, budget=200) is not None


def test_numbers_fold_arabic_indic_digits():
    assert check_numbers("نمو ٢٥٪ في ٢٠٢٥", AR_FULL) is None
    assert check_numbers("2025", "عام 2025") is None
    # A decimal written with the Arabic decimal separator is one number.
    assert check_numbers("٣٫٥ مليون", "نسبة ٣٫٥ مليون") is None


def test_number_not_in_full_text_is_rejected():
    assert check_numbers("نمو ٣٠٪ في ٢٠٢٥", AR_FULL) is not None
    assert check_numbers("grew 26%", EN_FULL) is not None
    # A part of a number is not the number.
    assert check_numbers("grew 5%", EN_FULL) is not None


def test_digit_script_is_copied_not_rewritten():
    # Same value, but the full text writes it in Arabic-Indic digits only.
    assert check_numbers("نمو 25%", AR_FULL) is not None


def test_latin_tokens_must_appear_in_full_text():
    assert check_latin_tokens("منصة OpenAI", AR_FULL) is None
    assert check_latin_tokens("منصة Anthropic", AR_FULL) is not None
    assert check_latin_tokens("platform Open", EN_FULL) is not None


def test_script_share_must_match_the_full_text():
    assert check_script("نمو المبيعات ٢٥٪ بعد منصة OpenAI", AR_FULL) is None
    assert check_script("Sales grew 25% after OpenAI", AR_FULL) is not None
    assert check_script("نمت المبيعات", EN_FULL) is not None
    assert check_script("Revenue grew 25%", EN_FULL) is None


EN_STATS = "The artificial intelligence industry continues explosive growth, with the global market reaching $890 billion in revenue, up 47% from last year, led by Microsoft and Q3 sales."


def test_english_paraphrase_is_free_but_numbers_and_names_are_kept():
    assert check_latin_tokens("The global market hit $890 billion in revenue, up 47% from last year", EN_STATS) is None
    assert check_latin_tokens("Revenue grew strongly, led by Microsoft", EN_STATS) is None
    # A capitalized word that starts a sentence is ordinary text.
    assert check_latin_tokens("Growth is fast. Markets expand", EN_STATS) is None


@pytest.mark.parametrize("short", [
    "The market hit $900 billion",        # number not in the full text
    "Growth was led by Google",           # new name mid-sentence
    "Growth was led by IBM",              # new acronym
    "Growth hit in Q4",                   # code with a digit
])
def test_english_new_names_codes_and_numbers_are_rejected(short):
    assert check_latin_tokens(short, EN_STATS) is not None


def test_arabic_full_text_keeps_every_latin_token_rule():
    assert check_latin_tokens("منصة market", AR_FULL) is not None


def test_small_overshoot_is_allowed():
    full = "x" * 300
    assert check_length("x" * 42, full, budget=40) is None
    assert check_length("x" * 43, full, budget=40) is not None
    # 5% of 200 is 10 chars.
    assert check_length("x" * 210, "x" * 400, budget=200) is None
    assert check_length("x" * 211, "x" * 400, budget=200) is not None


def test_list_item_overshoot_is_allowed():
    items = ["تحسين تجربة العملاء في جميع الفروع الرئيسية للشركة", "زيادة الإيرادات من الاشتراكات الشهرية المتكررة"]
    ok = ["ب" * 42, "ب" * 20]
    assert check_field(ok, items, 40) is None
    assert check_field(["ب" * 43, "ب" * 20], items, 40) is not None


def test_dropping_all_figures_is_rejected():
    assert check_figures("Sales rose a lot in the Saudi market", EN_FULL) == "dropped all figures"
    assert check_figures("Sales rose 25%", EN_FULL) is None
    assert check_figures("no figures anywhere", "no figures here either") is None
    assert check_field("Revenue grew strongly in the Saudi market after Riyadh", EN_FULL, 200) == "dropped all figures"
    # A list keeps at least one figure across all items, not in each item.
    full = ["Revenue grew 25% in the region last year", "Costs fell during the long winter season across sites"]
    assert check_field(["Revenue grew 25%", "Costs fell in winter"], full, 40) is None
    assert check_field(["Revenue grew strongly", "Costs fell in winter"], full, 40) == "dropped all figures"


@pytest.mark.parametrize("text", ["نمو — كبير", "نمو – كبير", "growth–rate", "growth…", "growth...", "", "   ", "ـــ"])
def test_form_rejects_em_dash_ellipsis_and_empty(text):
    assert check_form(text) is not None


def test_form_accepts_plain_text():
    assert check_form("نمو كبير، ثم استقرار.") is None


# ---------- endpoint ----------

def _fake_llm(reply):
    calls: list[dict] = []

    async def fake_call_llm(prompt, system_prompt="", **kwargs):
        calls.append({"prompt": prompt, "system": system_prompt, **kwargs})
        return reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)

    return calls, fake_call_llm


@pytest.fixture(autouse=True)
def _no_auth(monkeypatch):
    monkeypatch.delenv("SHORT_MODEL", raising=False)
    with patch("main.API_KEY", ""):
        yield


def _post(body: dict):
    return TestClient(app).post("/generate/short", json=body)


def _body(components, lang="ar", budgets=None):
    return {
        "lang": lang,
        "components": components,
        "budgets": budgets or {"calloutCard": {"title": 40, "content": 80}, "statCard": {"label": 40},
                               "keyTakeaways": {"title": 30, "items": 30}},
    }


def test_valid_short_is_returned(monkeypatch):
    calls, fake = _fake_llm({"c1": {"content": "ارتفعت المبيعات ٢٥٪ في ٢٠٢٥ بعد منصة OpenAI"}})
    monkeypatch.setattr(llm_orchestrator, "call_llm", fake)
    response = _post(_body([{"id": "c1", "type": "calloutCard", "props": {"title": "النمو", "content": AR_FULL}}]))
    assert response.status_code == 200
    data = response.json()
    assert data == {"short": {"c1": {"content": "ارتفعت المبيعات ٢٥٪ في ٢٠٢٥ بعد منصة OpenAI"}}, "rejected": {}}
    # The title fits its budget, so it is not sent and not shortened.
    sent = calls[0]["prompt"]
    assert "النمو" not in sent and AR_FULL in sent


@pytest.mark.parametrize("reply", [
    "not json at all",
    {"c1": "a string, not fields"},
    {"c1": {"content": "ارتفعت المبيعات ٣٠٪ في ٢٠٢٥"}},                      # number not in the full text
    {"c1": {"content": "Sales grew ٢٥٪ in ٢٠٢٥ after the OpenAI launch"}},  # translated
    {"c1": {"content": "ارتفعت المبيعات ٢٥٪ — في ٢٠٢٥"}},                    # em dash
    {"c1": {"content": AR_FULL}},                                            # not shorter
    {"c1": {"content": "ارتفعت", "title": "x"}},                              # a field that was not sent
    {},                                                                      # missing
])
def test_invalid_model_output_lands_in_rejected(monkeypatch, reply):
    _, fake = _fake_llm(reply)
    monkeypatch.setattr(llm_orchestrator, "call_llm", fake)
    response = _post(_body([{"id": "c1", "type": "calloutCard", "props": {"title": "النمو", "content": AR_FULL}}]))
    assert response.status_code == 200
    data = response.json()
    assert data["short"] == {}
    assert set(data["rejected"]) == {"c1"} and data["rejected"]["c1"]


def test_stat_value_is_never_sent(monkeypatch):
    calls, fake = _fake_llm({"s1": {"label": "مبيعات السوق السعودي ٢٠٢٥"}})
    monkeypatch.setattr(llm_orchestrator, "call_llm", fake)
    label = "إجمالي مبيعات الشركة في السوق السعودي خلال عام ٢٠٢٥ بعد التوسع"
    response = _post(_body([{"id": "s1", "type": "statCard", "props": {"value": "٩٨٧٦٥", "label": label}}]))
    assert response.status_code == 200
    assert response.json()["short"] == {"s1": {"label": "مبيعات السوق السعودي ٢٠٢٥"}}
    assert "٩٨٧٦٥" not in calls[0]["prompt"] and "value" not in json.loads(calls[0]["prompt"].split("INPUT:\n", 1)[1])["s1"]["fields"]


def test_value_budget_is_a_bad_request():
    response = _post(_body([{"id": "s1", "type": "statCard", "props": {"value": "1", "label": "x"}}],
                           budgets={"statCard": {"value": 4}}))
    assert response.status_code == 422


def test_list_items_keep_their_count(monkeypatch):
    items = ["تحسين تجربة العملاء في جميع الفروع الرئيسية", "زيادة الإيرادات من الاشتراكات الشهرية", "خفض التكاليف التشغيلية للمستودعات"]
    good = ["تحسين تجربة العملاء", "زيادة إيرادات الاشتراكات", "خفض التكاليف التشغيلية"]
    _, fake = _fake_llm({"k1": {"items": good}, "k2": {"items": good[:2]}})
    monkeypatch.setattr(llm_orchestrator, "call_llm", fake)
    response = _post(_body([
        {"id": "k1", "type": "keyTakeaways", "props": {"items": items}},
        {"id": "k2", "type": "keyTakeaways", "props": {"items": items}},
    ]))
    data = response.json()
    assert data["short"] == {"k1": {"items": good}}
    assert set(data["rejected"]) == {"k2"}


def test_component_within_budget_is_rejected_without_a_model_call(monkeypatch):
    calls, fake = _fake_llm({})
    monkeypatch.setattr(llm_orchestrator, "call_llm", fake)
    response = _post(_body([{"id": "c1", "type": "calloutCard", "props": {"content": "قصير"}}]))
    assert response.json() == {"short": {}, "rejected": {"c1": "nothing over budget"}}
    assert calls == []


def test_short_model_falls_back_to_component_model(monkeypatch):
    calls, fake = _fake_llm({})
    monkeypatch.setattr(llm_orchestrator, "call_llm", fake)
    body = _body([{"id": "c1", "type": "calloutCard", "props": {"content": AR_FULL}}])
    monkeypatch.setenv("COMPONENT_MODEL", "openai/component")
    _post(body)
    monkeypatch.setenv("SHORT_MODEL", "openai/short")
    _post(body)
    assert [c["model"] for c in calls] == ["openai/component", "openai/short"]


def test_prompt_rules_live_in_the_short_module():
    low = short_api.SHORT_SYSTEM_PROMPT.lower()
    for phrase in ("fusha", "same language", "do not translate", "exactly", "em dash", "ellipsis", "json"):
        assert phrase in low


def test_duplicate_ids_are_a_bad_request():
    c = {"id": "c1", "type": "calloutCard", "props": {"content": AR_FULL}}
    assert _post(_body([c, c])).status_code == 422


def test_model_failure_is_retryable(monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("down")
    monkeypatch.setattr(llm_orchestrator, "call_llm", boom)
    response = _post(_body([{"id": "c1", "type": "calloutCard", "props": {"content": AR_FULL}}]))
    assert response.status_code == 500 and response.json()["retryable"] is True


def test_body_over_the_cap_is_rejected():
    response = TestClient(app).post("/generate/short", content=b" " * 1_000_001, headers={"content-type": "application/json"})
    assert response.status_code == 413


# --- a figure keeps its sign, percent and scale ----------------------------------------------------------------------

@pytest.mark.parametrize("short,full", [
    ("Revenue grew by 2025% in Riyadh", "Revenue grew 25% during 2025 in Riyadh and Jeddah"),
    ("Revenue grew 25 million in 2025", "Revenue grew 25% during 2025 in Riyadh and Jeddah"),
    ("We raised 3 million", "We raised 3 billion riyals from two funds this year"),
    ("Growth is 5%", "Growth moved to -5% in the month of May this year"),
    ("ارتفعت المبيعات -٢٥٪", "ارتفعت المبيعات بنسبة ٢٥٪ خلال هذا العام"),
    ("ارتفعت المبيعات خمسين بالمئة عام ٢٠٢٥", "ارتفعت المبيعات بنسبة ٢٥٪ خلال عام ٢٠٢٥"),
])
def test_a_figure_with_another_sign_percent_or_scale_is_rejected(short, full):
    assert short_api.check_numbers(short, full)


@pytest.mark.parametrize("short,full", [
    ("Revenue grew 25% in 2025", "Revenue grew 25 percent during 2025 in Riyadh and Jeddah"),
    ("We raised $1.2M", "We raised 1.2 million dollars from two funds this year"),
    ("طلب 64% تقريرا", "وطلب 64% منهم تقريرا أسبوعيا"),
])
def test_the_same_figure_written_another_way_passes(short, full):
    assert short_api.check_numbers(short, full) is None


def test_too_much_text_is_refused_before_the_model_is_called(monkeypatch):
    async def never(*_a, **_k):
        raise AssertionError("model called")
    monkeypatch.setattr(short_api.llm_orchestrator, "call_llm", never)
    req = short_api.ShortRequest(lang="en", components=[{"id": "a", "type": "calloutCard", "props": {"content": "word " * 30000}}], budgets={"calloutCard": {"content": 100}})
    with pytest.raises(short_api.InputTooLongError):
        asyncio.run(short_api.shorten(req))
