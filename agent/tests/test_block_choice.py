"""Pros and cons, timeline, comparison table, quote and key number: the block the model picks reaches the app whole, once, or not at all."""

import json
import time
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

import llm_orchestrator
from generate_helpers import BODY_MARK, blk
from main import app
from prompts import format_component_selection_prompt

BOTH_MODES = pytest.mark.parametrize("mode", ["short", "sections"])


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("JEV_DISABLED", "1")
    with patch("main.API_KEY", ""):
        yield


def _spec(component_type: str, **props) -> dict:
    return {"component_type": component_type, "zone": "content", "priority": "high", "props": props}


def _build(mode: str, blocks: list[dict], specs: list[dict]) -> list[dict]:
    async def fake(prompt: str, system_prompt: str = "", **_: object) -> str:
        if BODY_MARK in prompt:
            return json.dumps({"components": specs})
        return json.dumps({"layout_type": "summary_layout", "confidence": 0.9, "reasoning": "test"})

    if mode == "sections":
        blocks = [blk("h", "heading", "Plan", 2), *blocks]
    with patch.object(llm_orchestrator, "call_llm", fake):
        response = TestClient(app).post("/generate/section", json={"mode": mode, "index": 1, "title": "", "source_blocks": blocks})
    assert response.status_code == 200, response.text
    return [c for c in response.json()["components"] if c["props"].get("text") != "Plan"]


def _types(components: list[dict]) -> list[str]:
    return [c["type"] for c in components]


def _text(components: list[dict]) -> str:
    return json.dumps([c["props"] for c in components], ensure_ascii=False)


# --- pros and cons ---------------------------------------------------------------------------------------------------

PROS = ["Monthly income the owner can plan on", "Customers come back more often"]
CONS = ["Owners must train their staff", "A monthly fee before the first result"]
PRO_CON = [_spec("proConItem", variant="pro", title="Pros", items=PROS), _spec("proConItem", variant="con", title="Cons", items=CONS)]


@BOTH_MODES
def test_labelled_lists_become_a_pros_card_and_a_cons_card(mode):
    blocks = [blk("a", "paragraph", "Pros"), blk("b", "bulletList", "\n".join(PROS)), blk("c", "paragraph", "Cons"), blk("d", "bulletList", "\n".join(CONS))]
    out = _build(mode, blocks, PRO_CON)
    assert [c["props"] for c in out] == [{"variant": "pro", "title": "Pros", "items": PROS}, {"variant": "con", "title": "Cons", "items": CONS}]
    assert [[r["block_id"] for r in c["source"]] for c in out] == [["a", "b"], ["c", "d"]]


def test_pros_and_cons_share_a_row():
    blocks = [blk("a", "paragraph", "Pros"), blk("b", "bulletList", "\n".join(PROS)), blk("c", "paragraph", "Cons"), blk("d", "bulletList", "\n".join(CONS))]
    out = _build("sections", blocks, PRO_CON)
    assert [c["layout"].get("group") for c in out] == ["s1-row-1", "s1-row-1"]


@BOTH_MODES
def test_a_one_line_list_is_split_at_its_commas_and_shown_once(mode):
    line = "المزايا: حجز سريع خلال دقيقة، ومقارنة واضحة بين الأسعار، ودفع إلكتروني آمن."
    items = ["حجز سريع خلال دقيقة،", "ومقارنة واضحة بين الأسعار،", "ودفع إلكتروني آمن."]
    out = _build(mode, [blk("a", "paragraph", line)], [_spec("proConItem", variant="pro", title="المزايا", items=items)])
    assert _types(out) == ["proConItem"]
    assert out[0]["props"]["items"] == ["حجز سريع خلال دقيقة", "ومقارنة واضحة بين الأسعار", "ودفع إلكتروني آمن."]


@BOTH_MODES
def test_a_sub_heading_that_names_the_card_is_its_title_not_a_second_label(mode):
    blocks = [blk("a", "heading", "Pros", 3), blk("b", "bulletList", "\n".join(PROS)), blk("c", "heading", "Cons", 3), blk("d", "bulletList", "\n".join(CONS))]
    out = _build(mode, blocks, PRO_CON)
    assert [(c["type"], c["props"]["title"]) for c in out] == [("proConItem", "Pros"), ("proConItem", "Cons")]


@BOTH_MODES
@pytest.mark.parametrize("items", [[*PROS, "Cheaper than every rival"], PROS[:1], ["Steady income", PROS[1]]], ids=["invented", "missing", "reworded"])
def test_a_card_that_does_not_hold_its_lines_whole_gives_way_to_the_text(mode, items):
    line = f"Pros: {PROS[0]}, {PROS[1]}."
    out = _build(mode, [blk("a", "paragraph", line)], [_spec("proConItem", variant="pro", title="Pros", items=items)])
    assert "proConItem" not in _types(out)
    assert _text(out).count(PROS[0]) == 1 and _text(out).count(PROS[1]) == 1 and "rival" not in _text(out)


# --- timeline --------------------------------------------------------------------------------------------------------

EVENTS = [("January", "test with five cafes."), ("March", "open to 50 cafes in Riyadh."), ("June", "launch.")]


@BOTH_MODES
@pytest.mark.parametrize("shape", ["one-paragraph", "one-line-each"])
def test_dated_events_become_timeline_events_in_order(mode, shape):
    lines = [f"{d}: {t}" for d, t in EVENTS]
    blocks = [blk("a", "paragraph", " ".join(lines))] if shape == "one-paragraph" else [blk(f"p{n}", "paragraph", ln) for n, ln in enumerate(lines)]
    out = _build(mode, blocks, [_spec("timelineEvent", date=d, title=t) for d, t in EVENTS])
    assert _types(out) == ["timelineEvent"] * 3
    assert [(c["props"]["date"], c["props"]["title"]) for c in out] == EVENTS


@BOTH_MODES
def test_an_event_with_a_changed_date_gives_way_to_the_text(mode):
    out = _build(mode, [blk("a", "paragraph", "January: test with five cafes.")], [_spec("timelineEvent", date="February", title="test with five cafes.")])
    assert "timelineEvent" not in _types(out) and "February" not in _text(out) and _text(out).count("January: test with five cafes.") == 1


# --- comparison table ------------------------------------------------------------------------------------------------

PLANS = "Basic costs 99 SAR a month and covers one branch. Growth costs 249 SAR a month and covers three branches."
ROWS = [["Basic", "costs 99 SAR a month", "and covers one branch."], ["Growth", "costs 249 SAR a month", "and covers three branches."]]


@BOTH_MODES
def test_options_described_in_prose_become_a_comparison_table(mode):
    out = _build(mode, [blk("a", "paragraph", PLANS)], [_spec("comparisonTable", headers=["Plan", "Price", "Coverage"], rows=ROWS)])
    assert [(c["type"], c["props"]) for c in out] == [("comparisonTable", {"headers": ["Plan", "Price", "Coverage"], "rows": ROWS})]
    assert {r["block_id"] for r in out[0]["source"]} == {"a"}


@BOTH_MODES
@pytest.mark.parametrize("change", ["cell", "lost-row", "figure-in-header", "long-header", "ragged"])
def test_a_table_that_adds_or_loses_something_gives_way_to_the_text(mode, change):
    headers, rows = ["Plan", "Price", "Coverage"], [list(r) for r in ROWS]
    if change == "cell":
        rows[0][1] = "costs 89 SAR a month"
    elif change == "lost-row":
        rows[1] = ["Growth", "costs 249 SAR a month", ""]
    elif change == "figure-in-header":
        headers[1] = "Price from 79"
    elif change == "long-header":
        headers[2] = "The number of branches the plan covers"
    else:
        rows[1] = rows[1][:2]
    out = _build(mode, [blk("a", "paragraph", PLANS)], [_spec("comparisonTable", headers=headers, rows=rows)])
    assert "comparisonTable" not in _types(out)
    assert _text(out).count("99 SAR") == 1 and _text(out).count("249 SAR") == 1


# --- a table block sent as "a | b" lines -----------------------------------------------------------------------------

TABLE = "الباقة | السعر\nأساسية | 99\nنمو | 249"


@BOTH_MODES
@pytest.mark.parametrize("picked", [True, False], ids=["model-made-the-table", "model-skipped-it"])
def test_a_table_block_is_shown_once_as_a_table(mode, picked):
    specs = [_spec("dataTable", headers=["الباقة", "السعر"], rows=[["أساسية", "99"], ["نمو", "249"]])] if picked else []
    out = _build(mode, [blk("t", "atom", TABLE)], [*specs, _spec("statCard", value="99")])
    assert _types(out) == ["dataTable"]
    assert out[0]["props"]["rows"] == [["أساسية", "99"], ["نمو", "249"]]


# --- quote -----------------------------------------------------------------------------------------------------------

@BOTH_MODES
@pytest.mark.parametrize("line, quote, author", [
    ("«السرعة أهم من الكمال» — سارة، مديرة المنتج", "«السرعة أهم من الكمال»", "— سارة، مديرة المنتج"),
    ("قال أحد اللاعبين: نحجز بالهاتف لأننا لا نجد بديلًا أسرع.", "نحجز بالهاتف لأننا لا نجد بديلًا أسرع.", "قال أحد اللاعبين"),
], ids=["name-after", "name-before"])
def test_a_quote_and_its_speaker_are_one_quote_card(mode, line, quote, author):
    out = _build(mode, [blk("a", "paragraph", line)], [_spec("quoteCard", quote=quote, author=author)])
    assert _types(out) == ["quoteCard"]
    assert (out[0]["props"]["quote"], out[0]["props"]["author"]) == (quote.strip("«»"), author.strip("— "))


# --- key number ------------------------------------------------------------------------------------------------------

@BOTH_MODES
def test_a_figure_without_a_label_is_not_shown_beside_its_own_sentence(mode):
    line = "Our app takes a 5% commission and keeps every booking safe."
    out = _build(mode, [blk("a", "paragraph", line)], [_spec("calloutCard", content=line), _spec("statCard", value="5%")])
    assert _types(out) == ["calloutCard"]


# --- words the note does not have ------------------------------------------------------------------------------------

def test_a_section_without_a_title_gives_the_model_no_made_up_title():
    seen: list[str] = []

    async def fake(prompt: str, system_prompt: str = "", **_: object) -> str:
        seen.append(prompt)
        return json.dumps({"components": [_spec("tldr"), _spec("calloutCard", title="", content="One plain opening line of the note.")]})

    with patch.object(llm_orchestrator, "call_llm", fake):
        body = {"mode": "sections", "index": 0, "title": "", "source_blocks": [blk("a", "paragraph", "One plain opening line of the note.")]}
        out = TestClient(app).post("/generate/section", json=body).json()["components"]
    assert "Title: Report" not in seen[0]
    assert "Report" not in _text(out)


def test_list_markers_the_model_copies_are_removed_so_the_heading_stays_above_its_list():
    blocks = [blk("i", "paragraph", "The team agreed to launch in March."), blk("h", "heading", "Decisions", 3), blk("l", "bulletList", "We start in Riyadh first.\nCard payment only at the start.")]
    specs = [_spec("tldr", content="The team agreed to launch in March."), _spec("keyTakeaways", items=["- We start in Riyadh first.", "- Card payment only at the start."])]
    out = _build("short", blocks, specs)
    assert _types(out) == ["tldr", "heading", "keyTakeaways"]
    assert out[2]["props"]["items"][0] == "We start in Riyadh first."


def test_the_prompt_describes_every_block_the_builder_accepts():
    prompt = format_component_selection_prompt({}, {})
    for name in ("proConItem", "timelineEvent", "comparisonTable", "quoteCard", "statCard"):
        assert f"### {name} Props" in prompt, name
    assert "{{" not in prompt


@BOTH_MODES
def test_a_quote_never_gets_a_speaker_the_note_does_not_name(mode):
    line = "It saves me an hour every single day."
    out = _build(mode, [blk("a", "paragraph", line)], [_spec("quoteCard", quote=line, author="A happy customer")])
    assert "quoteCard" not in _types(out)
    assert "happy" not in _text(out) and _text(out).count(line) == 1


@BOTH_MODES
def test_a_quote_card_drops_the_comma_that_led_to_the_speaker(mode):
    line = "“I would rather wait for the right person,” said Lina, the design lead."
    out = _build(mode, [blk("a", "paragraph", line)], [_spec("quoteCard", quote="“I would rather wait for the right person,”", author="said Lina, the design lead.")])
    assert [(c["type"], c["props"]["quote"]) for c in out] == [("quoteCard", "I would rather wait for the right person")]


# --- nothing lost, changed or repeated (CTO review) ------------------------------------------------------------------

def _count(components: list[dict], text: str) -> int:
    return " ".join(_text(components).split()).count(text)


@BOTH_MODES
def test_two_events_with_the_same_words_both_keep_them(mode):
    out = _build(mode, [blk("a", "paragraph", "January: pay the rent now. March: pay the rent now.")],
                 [_spec("timelineEvent", date=d, title="pay the rent now.") for d in ("January", "March")])
    assert [(c["props"]["date"], c["props"]["title"]) for c in out] == [("January", "pay the rent now."), ("March", "pay the rent now.")]


@BOTH_MODES
def test_only_the_text_beside_a_table_is_added_back(mode):
    text = "We offer two plans to cafes. Basic costs 99 SAR a month. Growth costs 249 SAR a month."
    out = _build(mode, [blk("a", "paragraph", text)], [_spec("comparisonTable", headers=["Plan", "Price"], rows=[["Basic", "costs 99 SAR a month."], ["Growth", "costs 249 SAR a month."]])])
    assert _types(out)[-1] == "comparisonTable" and len(out) == 2
    assert _count(out, "two plans to cafes") == 1 and _count(out, "99 SAR") == 1 and _count(out, "249 SAR") == 1


@BOTH_MODES
def test_only_the_reworded_event_is_added_back_as_text(mode):
    text = "January: test with five cafes. March: open to 50 cafes in Riyadh. June: launch in Jeddah."
    specs = [_spec("timelineEvent", date="January", title="test with five cafes."), _spec("timelineEvent", date="March", title="open in Riyadh."), _spec("timelineEvent", date="June", title="launch in Jeddah.")]
    out = _build(mode, [blk("a", "paragraph", text)], specs)
    assert _types(out).count("timelineEvent") == 2
    assert all(_count(out, t) == 1 for t in ("test with five cafes", "open to 50 cafes in Riyadh", "launch in Jeddah"))


EVENT = "January: test with five cafes."


@BOTH_MODES
@pytest.mark.parametrize("extra", [
    _spec("calloutCard", content=EVENT), _spec("calloutCard", title="Launch", content=EVENT),
    _spec("statCard", label=EVENT, value="five cafes"), _spec("timelineEvent", date="January", title="test with five cafes."),
], ids=["callout", "titled-callout", "stat", "same-card-twice"])
def test_a_line_already_in_a_timeline_event_is_not_shown_again(mode, extra):
    out = _build(mode, [blk("a", "paragraph", EVENT)], [extra, _spec("timelineEvent", date="January", title="test with five cafes.")])
    assert _types(out) == ["timelineEvent"]


@BOTH_MODES
def test_short_points_are_not_shown_in_a_list_and_in_a_pros_card(mode):
    out = _build(mode, [blk("a", "paragraph", "Pros"), blk("b", "bulletList", "Fast\nCheap")],
                 [_spec("keyTakeaways", title="Pros", items=["Fast", "Cheap"]), _spec("proConItem", variant="pro", title="Pros", items=["Fast", "Cheap"])])
    assert _types(out) == ["proConItem"]


@BOTH_MODES
@pytest.mark.parametrize("line, date, title", [
    ("May: sales grew -12% to $99.5.", "May", "sales grew 12% to 99.5."),
    ("May: sales grew -12% to $99.5.", "May", "sales grew -12 to $99.5."),
    ("مايو: نَفتحُ ٥٠ مقهى جديدًا.", "مايو", "نفتح 50 مقهى جديدا."),
], ids=["sign-and-currency", "percent", "arabic-marks-and-digits"])
def test_a_card_that_changes_a_sign_a_currency_or_a_digit_gives_way_to_the_text(mode, line, date, title):
    out = _build(mode, [blk("a", "paragraph", line)], [_spec("timelineEvent", date=date, title=title)])
    assert "timelineEvent" not in _types(out) and _count(out, line) == 1


@BOTH_MODES
@pytest.mark.parametrize("props", [{"author": "Lina"}, {"author": "the"}, {"author": "Lina", "source": "Forbes interview 2024"}])
def test_the_writers_own_words_are_never_given_to_a_person_named_nearby(mode, props):
    text = "Nobody answers the phone after nine. This costs Lina ten bookings a week."
    out = _build(mode, [blk("a", "paragraph", text)], [_spec("quoteCard", quote=text, **props)])
    assert "quoteCard" not in _types(out) and "Forbes" not in _text(out) and _count(out, "ten bookings a week") == 1


SUBHEADED = [blk("a", "heading", "Basic", 3), blk("b", "paragraph", "costs 99 SAR a month."), blk("c", "heading", "Growth", 3), blk("d", "paragraph", "costs 249 SAR a month.")]


@BOTH_MODES
@pytest.mark.parametrize("specs", [[], [_spec("comparisonTable", headers=["Plan", "Price"], rows=[["Basic", "costs 99 SAR a month."], ["Growth", "costs 249 SAR a month."]])]], ids=["no-card", "table-of-headings"])
def test_text_under_sub_headings_stays_under_its_own_heading(mode, specs):
    text = _text(_build(mode, SUBHEADED, specs or [_spec("statCard", value="99")]))
    assert [text.count(t) for t in ("Basic", "Growth", "99 SAR", "249 SAR")] == [1, 1, 1, 1]
    assert text.index("Basic") < text.index("99 SAR") < text.index("Growth") < text.index("249 SAR")


@BOTH_MODES
def test_a_paragraph_with_bars_is_not_a_table(mode):
    text = "Phone: 055 123 | Mail: a@b.co\nCity: Riyadh | Zip: 11564"
    out = _build(mode, [blk("a", "paragraph", text)], [_spec("statCard", value="11564")])
    assert "dataTable" not in _types(out) and _count(out, "055 123") == 1 and _count(out, "11564") == 1


@BOTH_MODES
def test_a_bar_inside_a_table_cell_stays_in_its_cell(mode):
    out = _build(mode, [blk("a", "atom", "Command | Use\nls|wc | counts files\ncat | prints files")], [_spec("statCard", value="1")])
    assert [(c["type"], c["props"]["rows"]) for c in out] == [("dataTable", [["ls|wc", "counts files"], ["cat", "prints files"]])]


@BOTH_MODES
@pytest.mark.parametrize("rows", [[ROWS[1], ROWS[0]], [ROWS[0], ROWS[0], ROWS[1]]], ids=["swapped", "repeated"])
def test_table_rows_keep_the_order_of_the_text_and_come_once(mode, rows):
    out = _build(mode, [blk("a", "paragraph", PLANS)], [_spec("comparisonTable", headers=["Plan", "Price", "Coverage"], rows=rows)])
    assert "comparisonTable" not in _types(out) and _count(out, "99 SAR") == 1 and _count(out, "249 SAR") == 1


@BOTH_MODES
def test_marks_inside_a_quote_are_kept_whole(mode):
    line = "“Fast” is better than “perfect” — Sara"
    out = _build(mode, [blk("a", "paragraph", line)], [_spec("quoteCard", quote="“Fast” is better than “perfect”", author="Sara")])
    assert [c["props"].get("quote") for c in out] == ["“Fast” is better than “perfect”"]


@BOTH_MODES
def test_a_question_above_both_sides_stays_a_heading(mode):
    blocks = [blk("a", "heading", "Should we open in Jeddah?", 3), blk("b", "bulletList", "\n".join(PROS)), blk("c", "bulletList", "\n".join(CONS))]
    out = _build(mode, blocks, [_spec("proConItem", variant="pro", title="", items=PROS), _spec("proConItem", variant="con", title="Downsides", items=CONS)])
    assert [(c["type"], c["props"].get("title")) for c in out] == [("heading", None), ("proConItem", "Pros"), ("proConItem", "Cons")]


@BOTH_MODES
def test_an_untitled_side_of_an_arabic_note_is_left_for_the_app_to_name(mode):
    items = ["حجز سريع خلال دقيقة", "دفع إلكتروني آمن"]
    out = _build(mode, [blk("b", "bulletList", "\n".join(items))], [_spec("proConItem", variant="pro", title="", items=items)])
    assert [(c["type"], c["props"]["title"]) for c in out] == [("proConItem", "")]


def test_generate_drops_a_block_the_document_does_not_support():
    async def fake(prompt: str, system_prompt: str = "", **_: object) -> str:
        if BODY_MARK in prompt:
            return json.dumps({"components": [_spec("timelineEvent", date="February", title="invented launch"), _spec("timelineEvent", date="January", title="test with five cafes."), _spec("proConItem", variant="con", items="slow setup")]})
        return json.dumps({"layout_type": "summary_layout", "confidence": 0.9, "reasoning": "test"})

    with patch.object(llm_orchestrator, "call_llm", fake):
        response = TestClient(app).post("/api/generate", json={"markdown_content": f"# Plan\n\n{EVENT}"})
    assert response.status_code == 200
    assert [c["props"].get("date") for c in response.json()["components"] if c["type"] in ("timelineEvent", "proConItem")] == ["January"]


# --- labels and lines a note holds more than once --------------------------------------------------------------------

def _sides(prefix: str, name: str, pros: list[str], cons: list[str], labels=("Pros", "Cons")) -> list[dict]:
    return [blk(f"{prefix}h", "heading", name, 3), blk(f"{prefix}1", "paragraph", labels[0]), blk(f"{prefix}2", "bulletList", "\n".join(pros)),
            blk(f"{prefix}3", "paragraph", labels[1]), blk(f"{prefix}4", "bulletList", "\n".join(cons))]


@BOTH_MODES
@pytest.mark.parametrize("names, labels, points", [
    (("Riyadh branch", "Jeddah branch"), ("Pros", "Cons"), (["Strong demand", "Known area"], ["High rent", "Few staff"], ["Low rent", "Sea view"], ["New market", "Slow permits"])),
    (("فرع الرياض", "فرع جدة"), ("المزايا", "العيوب"), (["طلب قوي", "موقع معروف"], ["إيجار مرتفع", "فريق قليل"], ["إيجار منخفض", "إطلالة بحرية"], ["سوق جديد", "تصاريح بطيئة"])),
], ids=["english", "arabic"])
def test_two_options_with_pros_and_cons_each_keep_their_own_cards(mode, names, labels, points):
    blocks = [*_sides("a", names[0], points[0], points[1], labels), *_sides("b", names[1], points[2], points[3], labels)]
    specs = [_spec("proConItem", variant=v, title=t, items=i) for v, t, i in zip(("pro", "con") * 2, labels * 2, points)]
    out = _build(mode, blocks, specs)
    assert [c["props"].get("text") or c["props"]["items"] for c in out] == [names[0], points[0], points[1], names[1], points[2], points[3]]


@BOTH_MODES
def test_a_month_named_again_later_adds_no_title_card(mode):
    blocks = [blk("a", "paragraph", "January: test with five cafes. March: launch."), blk("b", "bulletList", "January\nMarch")]
    specs = [_spec("timelineEvent", date="January", title="test with five cafes."), _spec("timelineEvent", date="March", title="launch."), _spec("bulletList", items=["January", "March"])]
    assert "headlineCard" not in _types(_build(mode, blocks, specs))


@BOTH_MODES
def test_a_list_of_names_stays_beside_the_table_that_compares_them(mode):
    blocks = [blk("a", "bulletList", "Basic\nGrowth"), blk("b", "paragraph", "Basic costs 99 SAR a month. Growth costs 249 SAR a month.")]
    specs = [_spec("keyTakeaways", items=["Basic", "Growth"]), _spec("comparisonTable", headers=["Plan", "Price"], rows=[["Basic", "costs 99 SAR a month."], ["Growth", "costs 249 SAR a month."]])]
    assert _types(_build(mode, blocks, specs)) == ["keyTakeaways", "comparisonTable"]


@BOTH_MODES
def test_events_that_differ_only_in_a_sign_both_stay(mode):
    out = _build(mode, [blk("a", "paragraph", "Sales: +5% in the north. Sales: -5% in the north.")], [_spec("timelineEvent", date="Sales", title=t) for t in ("+5% in the north.", "-5% in the north.")])
    assert [c["props"]["title"] for c in out] == ["+5% in the north.", "-5% in the north."]


@BOTH_MODES
def test_the_same_points_under_two_headings_are_both_kept(mode):
    blocks = [blk("a", "heading", "Basic plan", 3), blk("b", "paragraph", "Pros"), blk("c", "bulletList", "Fast\nCheap"),
              blk("d", "heading", "Growth plan", 3), blk("e", "paragraph", "Pros"), blk("f", "bulletList", "Fast\nCheap")]
    out = _build(mode, blocks, [_spec("proConItem", variant="pro", title="Pros", items=["Fast", "Cheap"])] * 2)
    assert _types(out).count("proConItem") == 2


def test_a_table_stands_under_the_heading_its_text_is_in():
    blocks = [blk("a", "heading", "First", 3), blk("b", "paragraph", "Basic"), blk("c", "paragraph", "This is the entry plan we started with."),
              blk("d", "heading", "Prices", 3), blk("e", "paragraph", "Basic costs 99 SAR a month. Growth costs 249 SAR a month.")]
    specs = [_spec("calloutCard", title="Basic", content="This is the entry plan we started with."), _spec("comparisonTable", headers=["Plan", "Price"], rows=[["Basic", "costs 99 SAR a month."], ["Growth", "costs 249 SAR a month."]])]
    assert _types(_build("short", blocks, specs)) == ["heading", "calloutCard", "heading", "comparisonTable"]


@BOTH_MODES
def test_a_heading_over_the_pros_names_them_when_the_cons_have_their_own_label(mode):
    blocks = [blk("a", "heading", "Pros", 3), blk("b", "bulletList", "\n".join(PROS)), blk("c", "paragraph", "Cons"), blk("d", "bulletList", "\n".join(CONS))]
    out = _build(mode, blocks, PRO_CON)
    assert [(c["type"], c["props"].get("title")) for c in out] == [("proConItem", "Pros"), ("proConItem", "Cons")]


@BOTH_MODES
@pytest.mark.parametrize("kind", ["dataTable", "comparisonTable", None])
def test_a_table_block_keeps_its_place_and_adds_no_title_card(mode, kind):
    blocks = [blk("a", "paragraph", "Revenue grew by 14% over last month."), blk("t", "atom", TABLE), blk("m", "heading", "المهام", 3), blk("s", "paragraph", "Finish the payment screen this week.")]
    specs = [_spec("calloutCard", content="Revenue grew by 14% over last month."), _spec("calloutCard", content="Finish the payment screen this week.")]
    if kind:
        specs.insert(1, _spec(kind, headers=["الباقة", "السعر"], rows=[["أساسية", "99"], ["نمو", "249"]]))
    out = _build(mode, blocks, specs)
    assert _types(out) == ["calloutCard", kind or "dataTable", "heading", "calloutCard"]


def _generate(markdown: str, specs: list[dict]) -> list[dict]:
    async def fake(prompt: str, system_prompt: str = "", **_: object) -> str:
        if BODY_MARK in prompt:
            return json.dumps({"components": specs})
        return json.dumps({"layout_type": "summary_layout", "confidence": 0.9, "reasoning": "test"})

    with patch.object(llm_orchestrator, "call_llm", fake):
        return TestClient(app).post("/api/generate", json={"markdown_content": markdown}).json()["components"]


def test_generate_keeps_a_quote_it_cannot_match_since_nothing_adds_the_text_back():
    out = _generate("# Plan\n\n“It saves me an hour a day,” said Lina, who runs three cafes.", [_spec("quoteCard", quote="It saves me an hour a day", author="Lina")])
    assert [c["props"]["quote"] for c in out if c["type"] == "quoteCard"] == ["It saves me an hour a day"]


def test_generate_names_an_english_side_in_english():
    out = _generate("# Plan\n\nFast setup today. Low cost overall.", [_spec("proConItem", variant="pro", title="Advantages", items=["Fast setup today.", "Low cost overall."])])
    assert [c["props"]["title"] for c in out if c["type"] == "proConItem"] == ["Pros"]


@BOTH_MODES
def test_a_number_card_takes_its_sentence_out_of_the_paragraph(mode):
    text = "We put the team on the first page. After one month orders grew by 18%."
    out = _build(mode, [blk("a", "paragraph", text)], [_spec("statCard", value="18%", label="After one month orders grew by 18%.")])
    assert _types(out) == ["bulletList", "statCard"]
    assert _count(out, "orders grew by 18%") == 1 and _count(out, "team on the first page") == 1


# --- real tables -----------------------------------------------------------------------------------------------------

@BOTH_MODES
@pytest.mark.parametrize("table, specs", [
    ("Plan | Price in SAR\nBasic | 99\nGrowth | 249", [_spec("comparisonTable", headers=["Option", "Cost"], rows=[["Basic", "99"], ["Growth", "249"]])]),
    ("Month | Event\nMarch | launch in Riyadh now\nJune | open two more branches", [_spec("timelineEvent", date="March", title="launch in Riyadh now"), _spec("timelineEvent", date="June", title="open two more branches")]),
    ("Plan | Branches | Users\nBasic | 1 | 10\nGrowth | 3 | 50", [_spec("comparisonTable", headers=["Plan", "Branches", "Users"], rows=[["Basic 1", "10", ""], ["Growth", "3", "50"]])]),
], ids=["new-headers", "events-from-rows", "cells-cut-wrong"])
def test_a_table_block_keeps_its_own_headers_and_cells(mode, table, specs):
    out = _build(mode, [blk("t", "atom", table)], specs)
    headers, *rows = [line.split(" | ") for line in table.split("\n")]
    assert [(c["type"], c["props"]["headers"], c["props"]["rows"]) for c in out] == [("dataTable", headers, rows)]


@BOTH_MODES
def test_two_tables_that_share_a_row_stay_under_their_own_headings(mode):
    blocks = [blk("a", "heading", "2024", 3), blk("b", "atom", "Plan | Price\nBasic | 99\nGrowth | 249"), blk("c", "paragraph", "Prices held steady for the whole year."),
              blk("d", "heading", "2025", 3), blk("e", "atom", "Plan | Price\nBasic | 99\nGrowth | 299"), blk("f", "paragraph", "Growth went up by fifty this year.")]
    specs = [_spec("dataTable", headers=["Plan", "Price"], rows=[["Basic", "99"], ["Growth", n]]) for n in ("249", "299")]
    out = _build(mode, blocks, [*specs, *[_spec("calloutCard", content=t) for t in ("Prices held steady for the whole year.", "Growth went up by fifty this year.")]])
    assert _types(out) == ["heading", "dataTable", "calloutCard", "heading", "dataTable", "calloutCard"]
    assert [c["props"]["rows"][1][1] for c in out if c["type"] == "dataTable"] == ["249", "299"]


TYPED = {"one-paragraph": [blk("a", "paragraph", TABLE)], "a-paragraph-each": [blk(f"a{n}", "paragraph", line) for n, line in enumerate(TABLE.split("\n"))]}


@BOTH_MODES
@pytest.mark.parametrize("shape", list(TYPED))
@pytest.mark.parametrize("kind", ["dataTable", "comparisonTable"])
def test_rows_typed_as_text_are_not_repeated_beside_their_table(mode, shape, kind):
    before, after = blk("x", "paragraph", "These are the two plans we sell today."), blk("y", "paragraph", "Both plans renew on the first of the month.")
    specs = [_spec("calloutCard", content=before["text"]), _spec(kind, headers=["الباقة", "السعر"], rows=[["أساسية", "99"], ["نمو", "249"]]), _spec("calloutCard", content=after["text"])]
    assert _types(_build(mode, [before, *TYPED[shape], after], specs)) == ["calloutCard", kind, "calloutCard"]


@BOTH_MODES
@pytest.mark.parametrize("shape", list(TYPED))
def test_a_typed_row_that_is_wrong_in_the_table_is_still_shown(mode, shape):
    out = _build(mode, TYPED[shape], [_spec("dataTable", headers=["الباقة", "السعر"], rows=[["أساسية", "99"], ["نمو", "199"]])])
    assert "نمو | 249" in _text(out)


REWORDED = {
    "en": ("Riders like the new menu in every branch.", "Riders love our brand-new menu everywhere in town."),
    "ar": ("يحب العملاء القائمة الجديدة في كل الفروع.", "يعشق الزبائن قائمتنا المبتكرة في جميع أنحاء المدينة."),
}


@BOTH_MODES
@pytest.mark.parametrize("lang", list(REWORDED))
@pytest.mark.parametrize("kind,field", [("tldr", "content"), ("headlineCard", "title"), ("calloutCard", "content")])
def test_a_reworded_card_never_stands_beside_the_original(mode, lang, kind, field):
    source, reworded = REWORDED[lang]
    out = _build(mode, [blk("a", "paragraph", source)], [_spec(kind, **{field: reworded})])
    assert reworded not in _text(out)
    assert _text(out).count(source.rstrip(".")) == 1


@BOTH_MODES
@pytest.mark.parametrize("lang", list(REWORDED))
@pytest.mark.parametrize("kind,field", [("tldr", "content"), ("headlineCard", "title"), ("calloutCard", "content")])
def test_a_card_in_the_words_of_the_note_stays(mode, lang, kind, field):
    source = REWORDED[lang][0]
    assert _types(_build(mode, [blk("a", "paragraph", source)], [_spec(kind, **{field: source})])) == [kind]


@BOTH_MODES
@pytest.mark.parametrize("labels,lines", [
    (["Step 1: ", "Step 2: "], ["Open the new branch in May", "Train the staff for two weeks"]),
    (["الخطوة الأولى: ", "الخطوة الثانية: "], ["افتتاح الفرع الجديد في مايو", "تدريب الموظفين لمدة أسبوعين كاملين"]),
])
def test_a_step_label_the_model_adds_does_not_cost_the_step_card(mode, labels, lines):
    specs = [_spec("stepCard", stepNumber=n, title=label + line) for n, (label, line) in enumerate(zip(labels, lines), 1)]
    out = _build(mode, [blk("a", "orderedList", "\n".join(lines))], specs)
    assert _types(out) == ["stepCard", "stepCard"]
    assert [c["props"]["title"] for c in out] == lines


@BOTH_MODES
def test_rows_in_the_middle_of_a_paragraph_keep_their_place(mode):
    first, last = "Our prices this year are below.", "Call us for more details today."
    out = _build(mode, [blk("a", "paragraph", f"{first}\nPlan | Price\nBasic | 99\nGrowth | 249\n{last}")],
                 [_spec("dataTable", headers=["Plan", "Price"], rows=[["Basic", "99"], ["Growth", "249"]])])
    assert _types(out)[1:-1] == ["dataTable"]
    assert first in _text(out[:1]) and last in _text(out[-1:]) and _text(out).count("Growth") == 1


@BOTH_MODES
@pytest.mark.parametrize("last", ["Growth | 249", "توصيل سريع"])
def test_the_last_line_of_a_block_is_not_the_label_of_the_next_block(mode, last):
    after = "Call us for more details today."
    out = _build(mode, [blk("a", "paragraph", f"Plan | Price\nBasic | 99\n{last}"), blk("b", "paragraph", after)], [_spec("calloutCard", content=after)])
    assert _text(out).count(last) == 1


@BOTH_MODES
@pytest.mark.parametrize("source,cut", [
    ("Riders like the new menu in every branch.", "Riders like the new menu."),
    ("يحب العملاء القائمة الجديدة في كل الفروع.", "يحب العملاء القائمة الجديدة."),
])
def test_a_card_that_cuts_a_sentence_short_does_not_stand_beside_it(mode, source, cut):
    out = _build(mode, [blk("a", "paragraph", source)], [_spec("calloutCard", content=cut)])
    assert cut not in _text(out) and _text(out).count(source.rstrip(".")) == 1


@BOTH_MODES
@pytest.mark.parametrize("first,second", [
    ("Riders like the new menu.", "Riders like the new menu in every branch."),
    ("هل الأسعار مناسبة للعملاء؟", "هل الأسعار مناسبة للعملاء في كل الفروع؟"),
    ("The price went up by 5.", "The price went up by 5.5 percent in May."),
])
def test_two_sentences_that_start_alike_are_both_shown(mode, first, second):
    specs = [_spec("calloutCard", content=first), _spec("calloutCard", content=second)]
    out = _build(mode, [blk("a", "paragraph", first), blk("b", "paragraph", second)], specs)
    assert [c["props"]["content"] for c in out] == [first, second]


@BOTH_MODES
@pytest.mark.parametrize("label,shown,rest", [
    ("Main risk", "Riders like the new menu.", "Prices went down by ten percent."),
    ("الخطر الأكبر", "يحب العملاء القائمة الجديدة.", "انخفضت الأسعار بنسبة عشرة بالمئة."),
])
def test_a_label_stays_above_a_card_that_holds_part_of_its_line(mode, label, shown, rest):
    out = _build(mode, [blk("a", "paragraph", f"{label}\n{shown} {rest}")], [_spec("calloutCard", content=shown)])
    assert _types(out) == ["headlineCard", "calloutCard"]
    assert out[0]["props"]["title"] == label and out[1]["props"]["content"] == f"{shown} {rest}"


@BOTH_MODES
def test_a_section_over_the_size_limit_is_refused(mode):
    with patch("section_api.MAX_INPUT_CHARS", 50):
        body = {"mode": mode, "index": 1, "title": "", "source_blocks": [blk("a", "paragraph", "Riders like the new menu. " * 5)]}
        response = TestClient(app).post("/generate/section", json=body)
    assert response.status_code == 422 and "limit 50" in response.json()["error"]


# --- a number card says only what the note says ----------------------------------------------------------------------

GROWTH = "Revenue grew by 14% last month in Riyadh."


@BOTH_MODES
@pytest.mark.parametrize("line,value,label,shown", [
    (GROWTH, "14%", "Growth", "14%"),
    (GROWTH, "14%", "Revenue grew by 14%", "14%"),
    (GROWTH, "14%", "lower costs across the board", "14%"),
    (GROWTH, "+14%", "Growth", "14%"),
    (GROWTH, "14", "Growth", "14%"),
    ("Prices went down by 10 percent in May.", "10%", "lower costs", "10 percent"),
    ("Prices went down by ten percent in May.", "ten percent", "lower costs", "ten percent"),
    ("We raised $1.2M from two funds.", "1.2 million", "Funding", "$1.2M"),
    ("يحجز 64% من اللاعبين بالهاتف.", "٦٤٪", "ارتفاع كبير في الطلب", "64%"),
    ("ارتفعت المبيعات ب14% في مايو.", "14%", "نمو", "14%"),
    ("ارتفعت المبيعات 14 في المئة هذا العام.", "14%", "نمو", "14 في المئة"),
])
def test_a_number_card_with_other_words_takes_the_sentence_of_the_note(mode, line, value, label, shown):
    out = _build(mode, [blk("a", "paragraph", line)], [_spec("statCard", value=value, label=label)])
    assert _types(out) == ["statCard"]
    assert (out[0]["props"]["value"], out[0]["props"]["title"]) == (shown, line)


@BOTH_MODES
@pytest.mark.parametrize("line,value", [
    (GROWTH, "4%"), (GROWTH, "15%"), ("Sales reached 1,250 dollars in one week.", "250 dollars"),
    ("We asked 10 people in May about it.", "10%"), ("The launch is on 14/05/2026 in Riyadh.", "14 days"),
])
def test_a_number_the_note_does_not_have_is_never_shown(mode, line, value):
    out = _build(mode, [blk("a", "paragraph", line)], [_spec("statCard", value=value, label=line)])
    assert _types(out) == ["bulletList"] and _text(out).count(line) == 1


@BOTH_MODES
@pytest.mark.parametrize("line,value,label", [
    (GROWTH, "14%", GROWTH),
    ("Revenue: 90,000 SAR", "90,000 SAR", "Revenue"),
    ("Revenue: 90,000 SAR", "90,000 SAR", "Revenue: 90,000 SAR"),
    ("90,000 SAR revenue", "90,000 SAR", "revenue"),
    ("Revenue | 90,000", "90,000", "Revenue"),
    ("الإيرادات: 90,000 ريال", "90,000 ريال", "الإيرادات"),
    ("40% of riders book by phone.", "40%", "of riders book by phone."),
])
def test_a_number_card_in_the_words_of_the_note_stands_alone(mode, line, value, label):
    out = _build(mode, [blk("a", "paragraph", line)], [_spec("statCard", value=value, label=label)])
    assert _types(out) == ["statCard"]
    assert (out[0]["props"]["value"], out[0]["props"]["title"]) == (value, label.split(":")[0])
    assert {r["block_id"] for r in out[0]["source"]} == {"a"}


@BOTH_MODES
def test_each_number_card_takes_its_own_sentence(mode):
    first, second = "Mobile traffic reached 40% of visits.", "Revenue grew by 14% in May."
    specs = [_spec("statCard", value="40%", label=second), _spec("statCard", value="14%", label="Growth"), _spec("statCard", value="14%", label="Income")]
    out = _build(mode, [blk("a", "paragraph", f"{first} {second}")], specs)
    assert [(c["props"]["value"], c["props"]["title"]) for c in out if c["type"] == "statCard"] == [("40%", first), ("14%", second)]


@BOTH_MODES
def test_of_two_sentences_with_the_same_figure_the_card_takes_the_one_its_label_is_about(mode):
    first, second = "Costs fell by 14% in May.", "Revenue grew by 14% in June."
    out = _build(mode, [blk("a", "paragraph", f"{first} {second}")], [_spec("statCard", value="14%", label="Revenue growth")])
    assert [c["props"]["title"] for c in out if c["type"] == "statCard"] == [second]
    assert [_text(out).count(s) for s in (first, second)] == [1, 1]


@BOTH_MODES
@pytest.mark.parametrize("other", [_spec("calloutCard", content=GROWTH), _spec("keyTakeaways", items=[GROWTH]), _spec("bulletList", items=[GROWTH])],
                         ids=["callout", "takeaways", "list"])
@pytest.mark.parametrize("card_first", [True, False])
def test_the_sentence_of_a_number_card_is_not_on_another_card_too(mode, other, card_first):
    card = _spec("statCard", value="14%", label="Growth")
    out = _build(mode, [blk("a", "paragraph", GROWTH)], [card, other] if card_first else [other, card])
    assert _types(out) == ["statCard"] and _text(out).count(GROWTH) == 1


@BOTH_MODES
def test_a_number_card_shows_no_change_or_trend_of_the_model(mode):
    line = "Revenue reached 90,000 SAR, down 14% on May."
    out = _build(mode, [blk("a", "paragraph", line)], [_spec("statCard", value="90,000 SAR", label=line, change=14, trend="up")])
    assert _types(out) == ["statCard"] and "change" not in out[0]["props"] and out[0]["props"]["changeType"] == "neutral"


NUMBERS = "Revenue: 90,000 SAR\nActive clubs: 38\nRepeat customers: 62%"
CARDS = [("Revenue", "90,000 SAR"), ("Active clubs", "38"), ("Repeat customers", "62%")]


@BOTH_MODES
@pytest.mark.parametrize("props", [
    {"items": NUMBERS.split("\n")},
    {"items": [{"label": line} for line in NUMBERS.split("\n")]},
    {"metrics": [{"label": label, "value": value} for label, value in CARDS]},
    {"title": "Our best numbers", "metrics": [{"label": f"Great {label}", "value": value} for label, value in CARDS]},
], ids=["texts", "labels", "metrics", "own-words"])
def test_a_row_of_numbers_is_one_number_card_for_each(mode, props):
    out = _build(mode, [blk("a", "paragraph", NUMBERS)], [_spec("metricRow", **props)])
    assert [(c["props"]["title"], c["props"]["value"]) for c in out if c["type"] == "statCard"] == CARDS
    assert set(_types(out)) == {"statCard"} and "Great" not in _text(out) and "best" not in _text(out)


@BOTH_MODES
def test_a_row_that_holds_no_number_shows_the_text(mode):
    out = _build(mode, [blk("a", "paragraph", GROWTH)], [_spec("metricRow", title="Our best numbers", items=["Growth: strong"])])
    assert "strong" not in _text(out) and _text(out).count(GROWTH) == 1


@BOTH_MODES
def test_a_number_card_holds_one_sentence(mode):
    first, second = "Orders grew by 18% after one month.", "We raised $1.2M from two funds."
    specs = [_spec("statCard", value="18%", label=f"{first} {second}"), _spec("statCard", value="$1.2M", label=second)]
    out = _build(mode, [blk("a", "paragraph", f"{first} {second}")], specs)
    assert [(c["type"], c["props"]["value"], c["props"]["title"]) for c in out] == [("statCard", "18%", first), ("statCard", "$1.2M", second)]


@BOTH_MODES
@pytest.mark.parametrize("other,left", [
    (_spec("keyTakeaways", title="Key numbers", items=[*NUMBERS.split("\n"), "The team works from Riyadh every day."]), ["keyTakeaways"]),
    (_spec("bulletList", items=[*NUMBERS.split("\n"), "The team works from Riyadh every day."]), ["bulletList"]),
    (_spec("calloutCard", content="Active clubs: 38 The team works from Riyadh every day."), None),
    (_spec("headlineCard", headline="Active clubs: 38"), None),
], ids=["takeaways", "list", "callout", "headline"])
@pytest.mark.parametrize("cards_first", [True, False])
def test_a_line_on_a_number_card_is_on_no_other_card(mode, other, left, cards_first):
    cards = [_spec("statCard", value=value, label=label) for label, value in CARDS]
    out = _build(mode, [blk("a", "paragraph", NUMBERS), blk("b", "paragraph", "The team works from Riyadh every day.")],
                 [*cards, other] if cards_first else [other, *cards])
    assert [(c["props"]["title"], c["props"]["value"]) for c in out if c["type"] == "statCard"] == CARDS
    text = _text(out)
    assert [text.count(t) for t in ("Revenue", "Active clubs", "Repeat customers", "The team works")] == [1, 1, 1, 1]
    if left:
        assert [t for t in _types(out) if t != "statCard"] == left


@BOTH_MODES
def test_a_number_card_is_never_taken_for_the_label_of_a_later_line(mode):
    again = "Owners choose their hours and players see them at once."
    out = _build(mode, [blk("a", "paragraph", again), blk("b", "paragraph", NUMBERS), blk("c", "paragraph", again)],
                 [_spec("calloutCard", content=again), *(_spec("statCard", value=value, label=label) for label, value in CARDS)])
    assert _text(out).count("Active clubs") == 1 and "headlineCard" not in _types(out)

# --- the figure is the note's figure: its sign, its percent and its scale stay with it ---------------------------------

@BOTH_MODES
@pytest.mark.parametrize("line,value,shown", [
    ("Growth moved to -5% in May.", "5%", "-5%"),
    ("Growth moved to −5% in May.", "-5%", "−5%"),
    ("تغير النمو إلى -5% في مايو.", "5%", "-5%"),
    ("Growth fell by 5% in May.", "-5%", "5%"),
    ("We raised 1.2 million dollars this year.", "1.2M", "1.2 million"),
    ("We raised 5 billion riyals this year.", "5", "5 billion"),
    ("جمعنا 5 مليارات ريال هذا العام.", "5", "5 مليارات"),
    ("The share will be 10-15% next year.", "10-15%", "10-15%"),
    ("About 1/3 of the riders pay by card.", "1/3", "1/3"),
    ("The rate is 3.5% this year.", "٣٫٥٪", "3.5%"),
    ("We have 1,250 members in Riyadh.", "١٬٢٥٠", "1,250"),
    ("Revenue reached 90,000 SAR in May.", "90000 SAR", "90,000 SAR"),
    ("Revenue reached 90000 SAR in May.", "90,000 SAR", "90000 SAR"),
    ("Owners drink two coffees a day at work.", "two coffees a day", "two coffees a day"),
])
def test_the_figure_keeps_its_sign_percent_and_scale(mode, line, value, shown):
    out = _build(mode, [blk("a", "paragraph", line)], [_spec("statCard", value=value, label="Growth")])
    assert [(c["type"], c["props"].get("value"), c["props"].get("title")) for c in out] == [("statCard", shown, line)]


@BOTH_MODES
@pytest.mark.parametrize("line,value", [
    ("We raised 5 billion riyals this year.", "5 million"), ("جمعنا 5 مليارات ريال هذا العام.", "5 ملايين"),
    ("The share will be 10-15% next year.", "15%"), ("The share will be 10-15% next year.", "10"),
    ("About 1/3 of the riders pay by card.", "3"), ("Call 050-123-4567 for a booking today.", "4567"),
    ("The launch is on 2026-05-14 in Riyadh.", "14"), ("The office opens at 8:30 every day.", "30"),
    ("The riders in Riyadh like the app.", "Riyadh"),
])
def test_a_part_of_a_range_date_or_other_number_is_no_figure(mode, line, value):
    out = _build(mode, [blk("a", "paragraph", line)], [_spec("statCard", value=value, label=line)])
    assert "statCard" not in _types(out) and _text(out).count(line) == 1


@BOTH_MODES
@pytest.mark.parametrize("label,line,value,figure", [("Revenue", "90,000 SAR", "Total revenue", "90,000 SAR"), ("الإيرادات", "90,000 ريال", "إجمالي الإيرادات", "90,000 ريال")])
def test_a_label_line_above_its_figure_names_the_card(mode, label, line, value, figure):
    out = _build(mode, [blk("a", "paragraph", f"{label}\n{line}\nClubs\n38")], [_spec("statCard", value=figure, label=value), _spec("statCard", value="38", label="Clubs")])
    assert [(c["type"], c["props"]["title"], c["props"]["value"]) for c in out] == [("statCard", label, figure), ("statCard", "Clubs", "38")]


@BOTH_MODES
def test_a_line_the_note_has_twice_stays_twice(mode):
    first, second = ["Revenue: 90,000 SAR", "Clubs: 38 in total"], ["Revenue: 90,000 SAR", "Clubs: 40 in total"]
    blocks = [blk("a", "heading", "January", 3), blk("b", "paragraph", "\n".join(first)), blk("c", "heading", "February", 3), blk("d", "paragraph", "\n".join(second))]
    out = _build(mode, blocks, [_spec("statCard", value="90,000 SAR", label="Revenue"), _spec("keyTakeaways", items=first), _spec("keyTakeaways", items=second)])
    text = _text(out)
    assert text.count("90,000 SAR") == 2 and text.count("38") == 1 and text.count("40 in total") == 1
    assert text.index("January") < text.index("90,000 SAR") < text.index("38 in total") < text.index("February") < text.rindex("90,000 SAR") < text.index("40 in total")


@BOTH_MODES
@pytest.mark.parametrize("line,cards", [
    ("Revenue: 90,000 SAR, clubs: 38, repeat customers: 62%", [("Revenue", "90,000 SAR"), ("clubs", "38"), ("repeat customers", "62%")]),
    ("الإيرادات: 90,000 ريال، الأندية: 38، العملاء العائدون: 62%", [("الإيرادات", "90,000 ريال"), ("الأندية", "38"), ("العملاء العائدون", "62%")]),
])
def test_labelled_figures_on_one_line_are_one_card_each(mode, line, cards):
    out = _build(mode, [blk("a", "paragraph", line)], [_spec("statCard", value=value, label=label) for label, value in cards])
    assert [(c["type"], c["props"]["title"], c["props"]["value"]) for c in out] == [("statCard", *card) for card in cards]
    prose = _build(mode, [blk("a", "paragraph", line)], [_spec("calloutCard", content=line)])
    assert [(c["type"], c["props"].get("title"), c["props"].get("value")) for c in prose] == [("statCard", *card) for card in cards]


@BOTH_MODES
def test_a_unit_the_value_already_has_is_not_added_again(mode):
    specs = [_spec("statCard", value="90,000 SAR", label="Revenue", unit="SAR"), _spec("statCard", value="38", label="Active clubs"), _spec("statCard", value="62", unit="%", label="Repeat customers")]
    out = _build(mode, [blk("a", "paragraph", NUMBERS)], specs)
    assert [(c["props"].get("title"), c["props"].get("value")) for c in out] == CARDS


@BOTH_MODES
def test_the_card_takes_the_sentence_that_has_the_figure_as_written(mode):
    line = "Most owners pay 99 SAR each month."
    out = _build(mode, [blk("a", "paragraph", "Basic | 99"), blk("b", "paragraph", line)], [_spec("statCard", value="99 SAR", label="Price")])
    assert [(c["props"]["value"], c["props"]["title"]) for c in out if c["type"] == "statCard"] == [("99 SAR", line)]
    assert _text(out).count("Basic") == 1


@BOTH_MODES
def test_the_same_number_line_under_two_headings_is_a_card_under_each(mode):
    blocks = [blk("a", "heading", "January", 3), blk("b", "paragraph", "Revenue: 90,000 SAR\nClubs: 38"), blk("c", "heading", "February", 3), blk("d", "paragraph", "Revenue: 90,000 SAR\nClubs: 40")]
    out = _build(mode, blocks, [_spec("statCard", value=v, label=l) for l, v in (("Revenue", "90,000 SAR"), ("Clubs", "38"), ("Revenue", "90,000 SAR"), ("Clubs", "40"))])
    assert [c["props"].get("text") or (c["props"]["title"], c["props"]["value"]) for c in out] == [
        "January", ("Revenue", "90,000 SAR"), ("Clubs", "38"), "February", ("Revenue", "90,000 SAR"), ("Clubs", "40")]


# --- a line that is a label and a figure is a number card, whatever card the model picks --------------------------------

@BOTH_MODES
@pytest.mark.parametrize("kind", ["paragraph", "bulletList"])
@pytest.mark.parametrize("specs", [
    [("keyTakeaways", {"items": NUMBERS.split("\n")})],
    [("statCard", {"value": "90,000 SAR", "label": "Revenue"}), ("keyTakeaways", {"items": NUMBERS.split("\n")[1:]})],
    [("bulletList", {"items": [{"text": line} for line in NUMBERS.split("\n")]})],
    [("calloutCard", {"content": NUMBERS})],
    [("tldr", {"content": NUMBERS.split("\n")[0]})],
])
def test_every_labelled_figure_is_a_number_card(mode, specs, kind):
    out = _build(mode, [blk("a", kind, NUMBERS)], [_spec(t, **p) for t, p in specs])
    assert [(c["type"], c["props"].get("title"), c["props"].get("value")) for c in out] == [("statCard", *card) for card in CARDS]


@BOTH_MODES
@pytest.mark.parametrize("line", ["Phone: 0501234567", "Phone: +966 50 123 4567", "Zip code: 11564", "Opened in: 2019", "Date: 2026-05-14", "Opens at: 8:30", "Address: 14 King Road", "الرمز البريدي: 11564", "سنة التأسيس: ٢٠١٩"])
def test_a_phone_date_year_or_code_line_is_not_made_a_number_card(mode, line):
    out = _build(mode, [blk("a", "paragraph", line)], [_spec("calloutCard", content=line)])
    assert "statCard" not in _types(out) and _text(out).count(line.split(":")[0]) == 1


@BOTH_MODES
def test_labelled_figures_in_a_table_or_a_long_list_stay_there(mode):
    table = _build(mode, [blk("a", "paragraph", NUMBERS)], [_spec("dataTable", headers=["Metric", "Value"], rows=[list(card) for card in CARDS])])
    assert _types(table) == ["dataTable"]
    lines = [f"Branch number {n}: {n} SAR" for n in range(11, 20)]
    long = _build(mode, [blk("a", "bulletList", "\n".join(lines))], [_spec("keyTakeaways", items=lines)])
    assert "statCard" not in _types(long) and all(_text(long).count(line) == 1 for line in lines)


def test_a_hostile_note_does_not_hold_the_service_up():
    from figures import read_figures
    from section_orchestrator import NUMBER_CARDS_MAX_ADDED, add_number_cards, true_number_cards
    from short_api import check_numbers
    note = "\n".join(line for n in range(1500) for line in (f"Item{n}: {n % 97} SAR", f"Some words of line {n} here"))
    start = time.perf_counter()
    read_figures("1." + "0" * 100_000 + "1")
    check_numbers("a" * 100_000, "a" * 100_000)
    added = add_number_cards([], note)
    true_number_cards(added, note)
    assert len(added) == NUMBER_CARDS_MAX_ADDED and time.perf_counter() - start < 5


def _number_cards_of(out):
    return [(c["props"]["title"], c["props"]["value"]) for c in out if c["type"] == "statCard"]


@BOTH_MODES
@pytest.mark.parametrize("lines,cards", [
    (["Clubs: 38", "Staff: 12", "Founded: 2019"], [("Clubs", "38"), ("Staff", "12")]),
    (["الأندية: 38", "الموظفون: 12", "سنة التأسيس: 2019"], [("الأندية", "38"), ("الموظفون", "12")]),
    (["Date: 14 May", "Time: 5 pm", "Floor: 3", "Seats: 120", "Price: 99 SAR"], [("Seats", "120"), ("Price", "99 SAR")]),
    (["الموعد: 14 مايو", "الساعة: 5 مساء", "الدور: 3"], []),
    (["Room: 12", "Version: 2", "Order number: 123", "Ext: 204"], []),
    (["Cards: 12 decks", "Load: 5 amps", "Timers: 4", "Pages: 7"], [("Cards", "12 decks"), ("Load", "5 amps"), ("Timers", "4"), ("Pages", "7")]),
])
def test_only_amounts_are_made_number_cards_and_the_rest_is_shown_once(mode, lines, cards):
    out = _build(mode, [blk("a", "paragraph", "\n".join(lines))], [_spec("tldr", content="zz")] if mode == "short" else [])
    assert _number_cards_of(out) == cards
    prose = _text([c for c in out if c["type"] != "statCard"])
    assert [prose.count(line) for line in lines] == [0 if tuple(line.split(": ")) in cards else 1 for line in lines]


@BOTH_MODES
def test_a_step_with_a_figure_is_a_step_only(mode):
    text = "Step 1: 3 eggs\nStep 2: 5 minutes"
    out = _build(mode, [blk("a", "paragraph", text)], [_spec("stepCard", step_number=1, title="3 eggs"), _spec("stepCard", step_number=2, title="5 minutes")])
    assert "statCard" not in _types(out) and _text(out).count("3 eggs") == 1 and _text(out).count("5 minutes") == 1


@BOTH_MODES
def test_a_figure_alone_under_its_heading_is_a_number_card(mode):
    blocks = [blk("a", "heading", "Revenue", 3), blk("b", "paragraph", "90,000 SAR"), blk("c", "heading", "Clubs", 3), blk("d", "paragraph", "38")]
    out = _build(mode, blocks, [_spec("statCard", value="90,000 SAR", label="Revenue"), _spec("statCard", value="38", label="Clubs")])
    assert _types(out) == ["heading", "statCard", "heading", "statCard"] and _text(out).count("Revenue") == 1
    assert [c["props"]["value"] for c in out if c["type"] == "statCard"] == ["90,000 SAR", "38"]


@BOTH_MODES
@pytest.mark.parametrize("line,value", [("Growth is 10–15% this year for us.", "15%"), ("Growth is 10–15% this year for us.", "10"), ("Growth is 10%-15% this year for us.", "10%")])
def test_half_of_a_range_is_no_figure(mode, line, value):
    out = _build(mode, [blk("a", "paragraph", line)], [_spec("statCard", value=value, label=line)])
    assert "statCard" not in _types(out) and _text(out).count(line) == 1
