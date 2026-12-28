"""POST /generate/section: build one section with stable ids, row groups and source references."""

import asyncio
import random
import re
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

import llm_orchestrator
from agent import DashboardState, run_direct_pipeline
from generate_helpers import BODY_MARK, blk, doc_blocks, fake_llm, para
from main import app
from section_api import SectionRequest, SourceBlock, blocks_to_markdown, build_section

ID_RE = re.compile(r"^s(\d+)-(\d+)$")
GROUP_RE = re.compile(r"^s(\d+)-row-(\d+)$")


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("JEV_DISABLED", "1")
    monkeypatch.setattr(llm_orchestrator, "call_llm", fake_llm())
    with patch("main.API_KEY", ""):
        yield


def _section_blocks(n: int) -> list[dict]:
    return [blk(f"h{n}-2", "heading", f"Section {n}", 2), blk(f"p{n}a", "paragraph", para(n, 1)), blk(f"p{n}b", "paragraph", para(n, 2)), blk(f"p{n}c", "paragraph", para(n, 3))]


def _post(body: dict):
    return TestClient(app).post("/generate/section", json=body)


def test_ids_and_row_groups_follow_the_section_number():
    response = _post({"mode": "sections", "index": 3, "title": "Section 3", "source_blocks": _section_blocks(3)})
    assert response.status_code == 200
    components = response.json()["components"]
    assert components
    for k, c in enumerate(components, 1):
        match = ID_RE.match(c["id"])
        assert match and match.groups() == ("3", str(k))
    groups = {c["layout"]["group"] for c in components if (c.get("layout") or {}).get("group")}
    assert groups, "three similar cards must form a row"
    assert all((m := GROUP_RE.match(g)) and m.group(1) == "3" for g in groups)


def test_first_heading_block_becomes_the_heading_component_with_a_whole_block_source():
    components = _post({"mode": "sections", "index": 1, "title": "", "source_blocks": _section_blocks(1)}).json()["components"]
    heading = components[0]
    assert heading["type"] == "heading" and heading["props"]["text"] == "Section 1" and heading["props"]["level"] == 2
    assert heading["source"] == [{"block_id": "h1-2", "start": 0, "end": len("Section 1")}]


def test_sections_mode_components_carry_source_references():
    blocks = _section_blocks(2)
    components = _post({"mode": "sections", "index": 2, "title": "Section 2", "source_blocks": blocks}).json()["components"]
    texts = {b["id"]: b["text"] for b in blocks}
    prose = [c for c in components if c["type"] == "calloutCard"]
    assert prose
    for c in prose:
        (ref,) = c["source"]
        assert c["props"]["content"] == texts[ref["block_id"]][ref["start"]:ref["end"]]


def test_short_mode_components_carry_source_references():
    blocks = [blk("t", "heading", "Short note", 1), blk("p1", "paragraph", para(1, 1)), blk("p2", "paragraph", para(1, 2))]
    components = _post({"mode": "short", "index": 0, "title": "", "source_blocks": blocks}).json()["components"]
    assert components
    texts = {b["id"]: b["text"] for b in blocks}
    for k, c in enumerate(components, 1):
        assert c["id"] == f"s0-{k}"
        (ref,) = c["source"]
        shown = c["props"]["text"] if c["type"] == "heading" else c["props"]["content"]
        assert shown == texts[ref["block_id"]][ref["start"]:ref["end"]]


def test_table_component_returns_a_block_level_reference():
    table = "| Region | Revenue |\n| --- | --- |\n| North | 42 |\n| South | 17 |"
    blocks = [blk("h", "heading", "Numbers", 2), blk("t", "dataTable", table), blk("p", "paragraph", para(1, 1))]
    components = _post({"mode": "sections", "index": 1, "title": "Numbers", "source_blocks": blocks}).json()["components"]
    (table_component,) = [c for c in components if c["type"] == "dataTable"]
    assert table_component["source"] == [{"block_id": "t", "start": None, "end": None}]


def test_figure_in_model_output_reaches_the_response():
    figure = {
        "component_type": "figureBlock", "zone": "content", "priority": "high",
        "props": {"width_hint": "full", "title": "By region", "spec": {"kind": "bar", "title": "By region", "items": [{"label": "North", "value": 42}, {"label": "South", "value": 17}]}},
    }
    blocks = [blk("h", "heading", "Regions", 2), blk("p", "paragraph", "Sales by region: North 42, South 17.")]
    with patch.object(llm_orchestrator, "call_llm", fake_llm(extra_specs=[figure])):
        components = _post({"mode": "sections", "index": 1, "title": "Regions", "source_blocks": blocks}).json()["components"]
    (fig,) = [c for c in components if c["type"] == "figureBlock"]
    assert fig["props"]["spec"]["kind"] == "bar" and fig["id"].startswith("s1-")
    assert fig["layout"]["width"] == "full"
    assert fig["source"] == [{"block_id": "p", "start": None, "end": None}]


def test_short_mode_matches_the_short_pipeline_apart_from_ids_groups_and_source():
    blocks = [blk("t", "heading", "Short note", 1), blk("p1", "paragraph", para(1, 1)), blk("p2", "paragraph", para(1, 2))]
    markdown = blocks_to_markdown([SourceBlock(**b) for b in blocks])
    state = DashboardState(markdown_content=markdown)
    asyncio.run(run_direct_pipeline(state))
    direct = [{"type": c["type"], "props": c["props"], "zone": c.get("zone"), "width": (c.get("layout") or {}).get("width")} for c in state.components]
    served = _post({"mode": "short", "index": 0, "title": "", "source_blocks": blocks}).json()["components"]
    got = [{"type": c["type"], "props": c["props"], "zone": c.get("zone"), "width": (c.get("layout") or {}).get("width")} for c in served]
    # Reason: the service adds each source heading as a heading component in front of the pipeline's cards.
    assert direct and got[0]["type"] == "heading" and got[0]["props"] == {"text": "Short note", "level": 1}
    assert got[1:] == direct


def test_ids_and_groups_are_unique_across_sections_in_any_finish_order():
    """Seeded random finish orders (delays differ per section): every id and group is unique across the response set."""
    rng = random.Random(20260718)

    async def trial(count: int) -> list[dict]:
        delays = {n: rng.random() * 0.02 for n in range(count)}

        async def slow_llm(prompt, *a, **k):
            await asyncio.sleep(delays[int(re.search(r"Section (\d+)", prompt).group(1))])
            return await fake_llm()(prompt, *a, **k)

        with patch.object(llm_orchestrator, "call_llm", slow_llm):
            order = list(range(count))
            rng.shuffle(order)
            results = await asyncio.gather(*[
                build_section(SectionRequest(mode="sections", index=n, title=f"Section {n}", source_blocks=[SourceBlock(**b) for b in _section_blocks(n)]))
                for n in order
            ])
        return [c for section in results for c in section]

    for _ in range(12):
        components = asyncio.run(trial(rng.randint(2, 8)))
        ids = [c["id"] for c in components]
        groups = {(c.get("layout") or {}).get("group") for c in components if (c.get("layout") or {}).get("group")}
        assert len(ids) == len(set(ids))
        assert all(ID_RE.match(i) for i in ids) and all(GROUP_RE.match(g) for g in groups)
        # a group belongs to exactly one section
        by_group: dict[str, set[str]] = {}
        for c in components:
            if g := (c.get("layout") or {}).get("group"):
                by_group.setdefault(g, set()).add(c["id"].split("-")[0])
        assert all(len(s) == 1 for s in by_group.values())


def test_a_section_whose_build_raises_returns_5xx_and_is_retryable():
    async def broken(*a, **k):
        raise RuntimeError("model down")

    with patch.object(llm_orchestrator, "call_llm", broken):
        response = _post({"mode": "sections", "index": 1, "title": "S", "source_blocks": _section_blocks(1)})
    assert response.status_code == 500
    assert response.json()["retryable"] is True


@pytest.mark.parametrize("body", [
    {},
    {"mode": "sections", "index": 1, "title": "S"},
    {"mode": "sections", "index": 1, "title": "S", "source_blocks": []},
    {"mode": "bogus", "index": 1, "title": "S", "source_blocks": [blk("a", "paragraph", "x")]},
    {"mode": "sections", "index": -1, "title": "S", "source_blocks": [blk("a", "paragraph", "x")]},
    {"mode": "sections", "index": "one", "title": "S", "source_blocks": [blk("a", "paragraph", "x")]},
    {"mode": "sections", "index": 1, "title": "S", "source_blocks": [blk("a", "paragraph", "x"), blk("a", "paragraph", "y")]},
])
def test_malformed_request_returns_4xx_and_is_not_retryable(body):
    response = _post(body)
    assert response.status_code == 422
    assert response.json()["retryable"] is False


def test_heading_block_without_level_returns_422():
    response = _post({"mode": "sections", "index": 1, "title": "S", "source_blocks": [blk("h", "heading", "No level"), blk("p", "paragraph", "x")]})
    assert response.status_code == 422
    assert response.json()["retryable"] is False


def test_oversize_body_returns_413_and_is_not_retryable():
    response = TestClient(app).post("/generate/section", content=b" " * 1_000_001, headers={"content-type": "application/json"})
    assert response.status_code == 413
    assert response.json() == {"error": "Body too large", "retryable": False}


def test_invalid_json_returns_400():
    response = TestClient(app).post("/generate/section", content=b"{", headers={"content-type": "application/json"})
    assert response.status_code == 400


def test_a_heading_only_section_needs_no_model_call():
    async def boom(*a, **k):
        raise AssertionError("no body, no model call")

    with patch.object(llm_orchestrator, "call_llm", boom):
        components = _post({"mode": "sections", "index": 4, "title": "", "source_blocks": [blk("h", "heading", "Only a heading", 2)]}).json()["components"]
    assert [c["type"] for c in components] == ["heading"] and components[0]["id"] == "s4-1"


def test_section_requires_the_api_key_when_one_is_set():
    with patch("main.API_KEY", "secret"):
        body = {"mode": "sections", "index": 1, "title": "S", "source_blocks": _section_blocks(1)}
        assert TestClient(app).post("/generate/section", json=body).status_code == 401


def test_api_generate_is_unchanged_by_the_new_routes():
    """/api/generate still reads only markdown_content and ignores source_blocks."""
    response = TestClient(app).post("/api/generate", json={"source_blocks": doc_blocks()})
    assert response.status_code == 400 and "markdown_content" in response.json()["error"]


STEP_LINES = [
    "Sign the lease for the kiosk location by March 15.",
    "Order the espresso machine and grinders (8-week lead time).",
    "Hire and train two baristas in April.",
    "Run a soft opening for nearby offices in the first week of May.",
    "Hold the public grand opening on May 20.",
]


def _steps_llm():
    """The shape the production models return for a numbered list: stepCards whose props are {"steps": [str, ...]}."""
    import json

    async def _fake(prompt: str, system_prompt: str = "", max_tokens: int = 4000, temperature: float = 0.7, model: str | None = None) -> str:
        if BODY_MARK in prompt:
            return json.dumps({"components": [
                {"component_type": "stepCard", "zone": "content", "priority": "high", "props": {"steps": STEP_LINES[:2], "width_hint": "half"}},
                {"component_type": "stepCard", "zone": "content", "priority": "high", "props": {"steps": STEP_LINES[2:4], "width_hint": "half"}},
                {"component_type": "stepCard", "zone": "content", "priority": "high", "props": {"steps": STEP_LINES[4:], "width_hint": "half"}},
            ]})
        return json.dumps({"layout_type": "summary_layout", "confidence": 0.9, "reasoning": "test"})

    return _fake


def _numbered_list_blocks() -> list[dict]:
    # The web app sends a numbered list as ONE paragraph unit, items joined by "\n" (service-blocks.ts).
    return [blk("p1", "paragraph", "The opening plan has five steps."), blk("p2", "paragraph", "\n".join(STEP_LINES))]


def _all_text(components: list[dict]) -> str:
    return " ".join(str(c["props"]) for c in components)


@pytest.mark.parametrize("mode, title", [("short", ""), ("sections", "Plan")])
def test_numbered_list_input_renders_every_step_in_order(mode, title):
    blocks = _numbered_list_blocks()
    if mode == "sections":
        blocks = [blk("h", "heading", "Plan", 2), *blocks]
    with patch.object(llm_orchestrator, "call_llm", _steps_llm()):
        components = _post({"mode": mode, "index": 1, "title": title, "source_blocks": blocks}).json()["components"]
    steps = [c["props"]["title"] for c in components if c["type"] == "stepCard"]
    assert steps == STEP_LINES
    # every source sentence appears (the intro sentence was in no component: the short-mode coverage guard adds it)
    assert all(text in _all_text(components) for text in ["The opening plan has five steps.", *STEP_LINES])


B_LINES = [
    "Our plan is to open a specialty coffee kiosk in the business district of Riyadh, serving office workers between 7 am and 3 pm.",
    "We expect around 180 cups a day in the first three months, rising to 260 cups a day by month six.",
    "Budget: the total startup budget is $85,000.",
    "Break-even is expected in month nine at roughly 230 cups a day with an average ticket of $4.80.",
]


def _b_like_llm():
    """What the production models did with input B: copy the first sentence, a metricRow that cannot be built, the steps; the rest is in no card."""
    import json

    async def _fake(prompt: str, system_prompt: str = "", max_tokens: int = 4000, temperature: float = 0.7, model: str | None = None) -> str:
        if BODY_MARK in prompt:
            return json.dumps({"components": [
                {"component_type": "tldr", "zone": "hero", "priority": "high", "props": {"content": B_LINES[0]}},
                {"component_type": "metricRow", "zone": "metrics", "priority": "high", "props": {"width_hint": "full"}},
                {"component_type": "stepCard", "zone": "content", "priority": "high", "props": {"steps": STEP_LINES, "width_hint": "full"}},
            ]})
        return json.dumps({"layout_type": "summary_layout", "confidence": 0.9, "reasoning": "test"})

    return _fake


def test_short_mode_keeps_every_source_sentence_once_and_in_source_order():
    blocks = [blk("b1", "paragraph", B_LINES[0]), blk("b2", "paragraph", B_LINES[1]), blk("b3", "paragraph", B_LINES[2]),
              blk("b4", "paragraph", "\n".join(STEP_LINES)), blk("b5", "paragraph", B_LINES[3])]
    with patch.object(llm_orchestrator, "call_llm", _b_like_llm()):
        components = _post({"mode": "short", "index": 0, "title": "", "source_blocks": blocks}).json()["components"]
    text = _all_text(components)
    for sentence in [*B_LINES, *STEP_LINES]:
        assert text.count(sentence) == 1, sentence
    positions = [text.index(s) for s in [B_LINES[0], B_LINES[1], B_LINES[2], *STEP_LINES, B_LINES[3]]]
    assert positions == sorted(positions)


def test_short_mode_adds_nothing_when_the_cards_already_carry_all_text():
    blocks = [blk("t", "heading", "Short note", 1), blk("p1", "paragraph", para(1, 1)), blk("p2", "paragraph", para(1, 2))]
    components = _post({"mode": "short", "index": 0, "title": "", "source_blocks": blocks}).json()["components"]
    assert [c["type"] for c in components] == ["heading", "calloutCard", "calloutCard"]


def _partly_covered_llm():
    """Card A copies the first two sentences, card B paraphrases the third."""
    import json

    async def _fake(prompt: str, system_prompt: str = "", max_tokens: int = 4000, temperature: float = 0.7, model: str | None = None) -> str:
        if BODY_MARK in prompt:
            return json.dumps({"components": [
                {"component_type": "calloutCard", "zone": "insights", "priority": "high", "props": {"title": "", "content": "The kiosk opens in May. It serves 120 cups a day."}},
                {"component_type": "calloutCard", "zone": "insights", "priority": "high", "props": {"title": "", "content": "Break even comes around month 9."}},
            ]})
        return json.dumps({"layout_type": "summary_layout", "confidence": 0.9, "reasoning": "test"})

    return _fake


def test_short_mode_partly_covered_paragraph_shows_each_source_sentence_once():
    sentences = ["The kiosk opens in May.", "It serves 120 cups a day.", "Break-even is month nine."]
    blocks = [blk("p", "paragraph", " ".join(sentences))]
    with patch.object(llm_orchestrator, "call_llm", _partly_covered_llm()):
        components = _post({"mode": "short", "index": 0, "title": "", "source_blocks": blocks}).json()["components"]
    text = _all_text(components)
    assert all(text.count(sentence) == 1 for sentence in sentences), text


def _fixed_llm(components: list[dict]):
    import json

    async def _fake(prompt: str, system_prompt: str = "", max_tokens: int = 4000, temperature: float = 0.7, model: str | None = None) -> str:
        if BODY_MARK in prompt:
            return json.dumps({"components": components})
        return json.dumps({"layout_type": "summary_layout", "confidence": 0.9, "reasoning": "test"})

    return _fake


MEETING_INTRO = "The team met on Tuesday to review the launch checklist."
MEETING_ITEMS = ["Sara will update the pricing page by Friday.", "Omar will email the beta users about the new date.", "Lina will book the demo room for next week."]


def _spec(component_type: str, **props) -> dict:
    return {"component_type": component_type, "zone": "content", "priority": "high", "props": props}


def test_short_mode_drops_a_card_that_only_repeats_another_cards_sentence_even_without_a_gap():
    # Recorded shape (fixed-v4-meeting.json): tldr holds the intro sentence and a headlineCard has it as its title.
    blocks = [blk("m1", "paragraph", MEETING_INTRO), blk("m2", "paragraph", "\n".join(MEETING_ITEMS))]
    specs = [_spec("tldr", content=MEETING_INTRO), _spec("headlineCard", title=MEETING_INTRO),
             *[_spec("calloutCard", title="", content=t) for t in MEETING_ITEMS]]
    with patch.object(llm_orchestrator, "call_llm", _fixed_llm(specs)):
        components = _post({"mode": "short", "index": 0, "title": "", "source_blocks": blocks}).json()["components"]
    text = _all_text(components)
    assert all(text.count(sentence) == 1 for sentence in [MEETING_INTRO, *MEETING_ITEMS]), text
    assert [c["type"] for c in components].count("calloutCard") == 3


def test_short_mode_keeps_a_label_title_above_a_longer_callout():
    sentence = "Break-even is expected in month nine at roughly 230 cups a day."
    with patch.object(llm_orchestrator, "call_llm", _fixed_llm([_spec("calloutCard", title="Break-even", content=sentence), _spec("tldr", content=sentence)])):
        components = _post({"mode": "short", "index": 0, "title": "", "source_blocks": [blk("p", "paragraph", sentence)]}).json()["components"]
    callouts = [c for c in components if c["type"] == "calloutCard"]
    assert callouts and callouts[0]["props"]["title"] == "Break-even"
    assert _all_text(components).count(sentence) == 1


# --- step cards and their "Step one:" labels (t_9573c564) ------------------------------------------------------------

STEP_TEXTS = ["talk to ten customers and write down their problems.", "build a small version in two weeks.",
              "ask for payment early and measure the result."]
AR_TEXTS = ["تحدث مع عشرة عملاء واكتب مشاكلهم.", "ابنِ نسخة صغيرة خلال أسبوعين.", "اطلب الدفع مبكرا وقس النتيجة."]
STEP_CASES = {
    "english-words": (["Step one", "Step two", "Step three"], STEP_TEXTS),
    "digits": (["Step 1", "Step 2", "Step 3"], STEP_TEXTS),
    "arabic-ordinals": (["الخطوة الأولى", "الخطوة الثانية", "الخطوة الثالثة"], AR_TEXTS),
    "arabic-digits": (["الخطوة ١", "الخطوة ٢", "الخطوة ٣"], AR_TEXTS),
}
# How the model returns the three cards: without the label, with the label as the card's title, inside one steps list.
STEP_SHAPES = {
    "label-dropped": lambda labels, texts: [_spec("stepCard", title=t) for t in texts],
    "label-as-title": lambda labels, texts: [_spec("stepCard", title=lb, description=t) for lb, t in zip(labels, texts)],
    "steps-list": lambda labels, texts: [_spec("stepCard", steps=[f"{lb}: {t}" for lb, t in zip(labels, texts)])],
}
BOTH_MODES = pytest.mark.parametrize("mode", ["short", "sections"])


def _lines(labels: list[str], texts: list[str]) -> list[str]:
    return [f"{lb}: {t}" for lb, t in zip(labels, texts)]


def _build(mode: str, lines: list[str], specs: list[dict]) -> list[dict]:
    blocks = [blk(f"p{n}", "paragraph", line) for n, line in enumerate(lines)]
    if mode == "sections":
        blocks = [blk("h", "heading", "Plan", 2), *blocks]
    with patch.object(llm_orchestrator, "call_llm", _fixed_llm(specs)):
        response = _post({"mode": mode, "index": 1, "title": "Plan" if mode == "sections" else "", "source_blocks": blocks})
    assert response.status_code == 200
    return [c for c in response.json()["components"] if c["type"] != "heading"]


def _titles(components: list[dict]) -> list[str]:
    return [c["props"]["title"] for c in components if c["type"] == "stepCard"]


@BOTH_MODES
@pytest.mark.parametrize("shape", STEP_SHAPES)
@pytest.mark.parametrize("case", STEP_CASES)
def test_labelled_steps_become_step_cards_only_without_the_label(mode, shape, case):
    labels, texts = STEP_CASES[case]
    components = _build(mode, _lines(labels, texts), STEP_SHAPES[shape](labels, texts))
    assert [c["type"] for c in components] == ["stepCard"] * 3, components
    assert _titles(components) == texts
    assert [c["props"]["description"] for c in components] == ["", "", ""]
    assert all(len(c["source"]) == 1 for c in components)


@BOTH_MODES
def test_steps_that_start_at_three_keep_their_labels(mode):
    labels = ["Step 3", "Step 4", "Step 5"]
    components = _build(mode, _lines(labels, STEP_TEXTS), STEP_SHAPES["label-dropped"](labels, STEP_TEXTS))
    assert [c["type"] for c in components] == ["stepCard"] * 3, components
    assert _titles(components) == _lines(labels, STEP_TEXTS)


@BOTH_MODES
@pytest.mark.parametrize("shape", ["label-dropped", "label-as-title"])
def test_a_label_that_is_not_a_step_label_stays(mode, shape):
    labels = ["Week one", "Week two", "Week three"]
    components = _build(mode, _lines(labels, STEP_TEXTS), STEP_SHAPES[shape](labels, STEP_TEXTS))
    assert [c["type"] for c in components] == ["stepCard"] * 3, components
    assert _titles(components) == _lines(labels, STEP_TEXTS)


@BOTH_MODES
def test_a_real_extra_line_beside_labelled_steps_is_still_added(mode):
    labels, texts = STEP_CASES["english-words"]
    extra = "The budget for all of this is 500 dollars."
    components = _build(mode, [*_lines(labels, texts), extra], STEP_SHAPES["label-dropped"](labels, texts))
    assert [c["type"] for c in components] == ["stepCard"] * 3 + ["bulletList"], components
    assert _titles(components) == texts
    assert components[-1]["props"]["items"] == [{"text": extra}]


@BOTH_MODES
def test_two_separate_runs_of_steps_are_each_counted_from_one(mode):
    labels, texts = ["Step one", "Step two"], STEP_TEXTS[:2]
    middle = "After the launch the team starts the second round of work."
    second = ["call the first buyers again next month.", "fix the three biggest complaints first."]
    specs = [*STEP_SHAPES["label-dropped"](labels, texts), _spec("calloutCard", title="", content=middle),
             *STEP_SHAPES["label-dropped"](labels, second)]
    components = _build(mode, [*_lines(labels, texts), middle, *_lines(labels, second)], specs)
    assert [c["type"] for c in components] == ["stepCard", "stepCard", "calloutCard", "stepCard", "stepCard"], components
    assert _titles(components) == [*texts, *second]


@BOTH_MODES
def test_a_card_that_matches_no_source_line_is_left_alone(mode):
    """A reworded card gets no label; the source line it does not carry is still shown."""
    line = "Step one: talk to ten customers and write down their problems."
    components = _build(mode, [line], [_spec("stepCard", title="Interview customers")])
    assert _titles(components) in ([], ["Interview customers"])
    assert _all_text(components).count(line) == 1


@BOTH_MODES
def test_cards_follow_the_source_order_before_labels_are_judged(mode):
    """The model returns the paragraph last; in source order it ends the first run, so "Step two" is no longer card 2."""
    labels, texts = STEP_CASES["english-words"]
    first, second, third = _lines(labels, texts)
    middle = "After the launch the team starts the second round of work."
    specs = [*STEP_SHAPES["label-dropped"](labels, texts), _spec("calloutCard", title="", content=middle)]
    components = _build(mode, [first, middle, second, third], specs)
    assert [c["type"] for c in components] == ["stepCard", "calloutCard", "stepCard", "stepCard"], components
    assert _titles(components) == [texts[0], second, third]


@BOTH_MODES
def test_two_steps_with_the_same_title_do_not_swap_labels(mode):
    buyers, sellers = "Ask ten buyers about the price.", "Ask ten sellers about the cost."
    specs = [_spec("stepCard", title="Research", description=sellers), _spec("stepCard", title="Research", description=buyers)]
    components = _build(mode, [f"Step one: Research\n{buyers}", f"Step two: Research\n{sellers}"], specs)
    cards = sorted((c["props"]["description"], c["props"]["title"]) for c in components if c["type"] == "stepCard")
    if mode == "sections":
        assert cards == [(buyers, "Research"), (sellers, "Research")], components
    else:  # the list of both whole labelled lines holds each card entirely, so it replaces them
        assert not cards, components
        assert _list_items(components) == [f"Step one: Research {buyers}", f"Step two: Research {sellers}"]


@BOTH_MODES
def test_a_card_titled_with_a_symbol_does_not_take_a_line_whose_text_is_a_symbol(mode):
    other = "The rest of this page is about something else."
    components = _build(mode, ["Budget: —", other], [_spec("stepCard", title="—", description=other)])
    assert _titles(components) == ["—"], components


@BOTH_MODES
@pytest.mark.parametrize("dash", ["-", "–", "—"], ids=["hyphen", "en-dash", "em-dash"])
def test_a_step_label_separated_by_a_dash(mode, dash):
    lines = [f"{lb} {dash} {t}" for lb, t in zip(["Step one", "Step two", "Step three"], STEP_TEXTS)]
    components = _build(mode, lines, STEP_SHAPES["label-dropped"]([], STEP_TEXTS))
    assert [c["type"] for c in components] == ["stepCard"] * 3, components
    assert _titles(components) == STEP_TEXTS


# --- step cards beside a list card that shows the same lines ----------------------------------------------------------

# Rebuilt from a live short-mode reply (card types: headlineCard, stepCard, stepCard, calloutCard, calloutCard, keyTakeaways).
LIVE_CASES = {name: STEP_CASES[name] for name in ("english-words", "arabic-ordinals")}
CLOSING = "تجربة النشر"


def _items(component: dict) -> list[str]:
    props = component["props"]
    return [i if isinstance(i, str) else i["text"] for i in props.get("items", [props.get("text", "")])]


def _list_items(components: list[dict]) -> list[str]:
    return [item for c in components if c["type"] in ("bulletList", "keyTakeaways") for item in _items(c)]


@BOTH_MODES
@pytest.mark.parametrize("case", LIVE_CASES)
def test_a_list_holding_every_step_replaces_the_incomplete_step_cards(mode, case):
    labels, texts = LIVE_CASES[case]
    lines = _lines(labels, texts)
    specs = [_spec("headlineCard", title=lines[0]), _spec("stepCard", title=texts[1]), _spec("stepCard", title=texts[2]),
             _spec("calloutCard", title="", content=lines[0]), _spec("calloutCard", title="", content=CLOSING),
             _spec("keyTakeaways", items=lines)]
    components = _build(mode, [*lines, CLOSING], specs)
    assert not _titles(components), components
    assert _list_items(components) == lines
    assert all(_all_text(components).count(text) == 1 for text in [*texts, CLOSING]), components


@BOTH_MODES
def test_a_bullet_list_holding_every_step_replaces_the_step_cards(mode):
    labels, texts = STEP_CASES["english-words"]
    lines = [*_lines(labels, texts), "The budget for all of this is 500 dollars."]
    specs = [_spec("stepCard", title=texts[1]), _spec("stepCard", title=texts[2]), _spec("bulletList", items=lines)]
    components = _build(mode, lines, specs)
    assert not _titles(components), components
    assert _list_items(components) == lines


@BOTH_MODES
@pytest.mark.parametrize("list_type", ["keyTakeaways", "bulletList"])
@pytest.mark.parametrize("labelled", [True, False], ids=["items-with-labels", "items-without"])
def test_a_list_that_only_repeats_the_step_cards_is_dropped(mode, list_type, labelled):
    labels, texts = STEP_CASES["english-words"]
    lines = _lines(labels, texts)
    specs = [*STEP_SHAPES["label-dropped"](labels, texts), _spec(list_type, items=lines if labelled else texts)]
    components = _build(mode, lines, specs)
    assert [c["type"] for c in components] == ["stepCard"] * 3, components
    assert _titles(components) == texts


@BOTH_MODES
@pytest.mark.parametrize("list_type", ["keyTakeaways", "bulletList"])
def test_only_the_repeated_items_leave_a_list_that_lacks_some_steps(mode, list_type):
    labels, texts = STEP_CASES["english-words"]
    lines = _lines(labels, texts)
    extra = "The budget for all of this is 500 dollars."
    specs = [*STEP_SHAPES["label-dropped"](labels, texts), _spec(list_type, items=[lines[1], lines[2], extra])]
    components = _build(mode, [*lines, extra], specs)
    assert _titles(components) == texts, components
    assert _list_items(components) == [extra]


@BOTH_MODES
def test_steps_with_nested_lines_are_not_repeated_as_a_list(mode):
    lines = ["Step one: talk to ten customers today.", "Ask them what they pay now.", "Step two: build a small version soon."]
    block = blk("p", "orderedList", "\n".join(lines))
    block["line_depths"] = [0, 1, 0]
    blocks = [block] if mode == "short" else [blk("h", "heading", "Plan", 2), block]
    specs = [_spec("stepCard", title="talk to ten customers today.", description=lines[1]),
             _spec("stepCard", title="build a small version soon."), _spec("keyTakeaways", items=lines)]
    with patch.object(llm_orchestrator, "call_llm", _fixed_llm(specs)):
        response = _post({"mode": mode, "index": 1, "title": "Plan", "source_blocks": blocks})
    components = [c for c in response.json()["components"] if c["type"] != "heading"]
    assert [c["type"] for c in components] == ["stepCard", "stepCard"], components
    assert [c["props"]["description"] for c in components] == [lines[1], ""]


@BOTH_MODES
def test_takeaways_in_other_words_than_the_steps_stay_whole(mode):
    labels, texts = STEP_CASES["english-words"]
    lines = _lines(labels, texts)
    other = ["Customers come first in this plan.", "Money is asked for before the launch."]
    specs = [*STEP_SHAPES["label-dropped"](labels, texts), _spec("keyTakeaways", items=other)]
    components = _build(mode, [*lines, *other], specs)
    assert _titles(components) == texts, components
    (takeaways,) = [c for c in components if c["type"] == "keyTakeaways"]
    assert takeaways["props"]["items"] == other


# --- a list never takes a label with it, keeps the source order, and short repeated lines show once -------------------

BUDGET = "The budget for all of this is 500 dollars."
TWO_LINES = ["Step one: Talk to ten customers today.", "Step two: Build a small version soon."]
TWO_BARE = ["Talk to ten customers today.", "Build a small version soon."]


@BOTH_MODES
def test_a_list_without_labels_never_replaces_cards_that_carry_them(mode):
    specs = [*STEP_SHAPES["label-dropped"]([], TWO_BARE), _spec("keyTakeaways", items=[*TWO_BARE, BUDGET])]
    components = _build(mode, [*TWO_LINES, BUDGET], specs)
    assert _titles(components) == TWO_BARE, components  # numbered 1 and 2: the cards still say "Step one" / "Step two"
    assert _list_items(components) == [BUDGET]


@BOTH_MODES
def test_labels_in_nested_lines_are_not_lost_to_a_card_with_the_bare_lines(mode):
    parent = "Open the plan with some research."
    block = blk("p", "orderedList", "\n".join([parent, *TWO_LINES]))
    block["line_depths"] = [0, 1, 1]
    blocks = [block] if mode == "short" else [blk("h", "heading", "Plan", 2), block]
    specs = [_spec("stepCard", title=parent, description="\n".join(TWO_BARE)), _spec("keyTakeaways", items=TWO_LINES)]
    with patch.object(llm_orchestrator, "call_llm", _fixed_llm(specs)):
        response = _post({"mode": mode, "index": 1, "title": "Plan", "source_blocks": blocks})
    text = _all_text(response.json()["components"])
    assert all(line in text for line in TWO_LINES), text


@BOTH_MODES
def test_a_list_matching_two_separate_runs_keeps_the_source_order(mode):
    lines = [TWO_LINES[0], BUDGET, TWO_LINES[1]]
    specs = [_spec("stepCard", title=TWO_BARE[0]), _spec("calloutCard", title="", content=BUDGET),
             _spec("stepCard", title=TWO_BARE[1]), _spec("keyTakeaways", items=TWO_LINES)]
    components = _build(mode, lines, specs)
    assert [c["type"] for c in components] == ["stepCard", "calloutCard", "stepCard"], components
    assert _titles(components) == [TWO_BARE[0], TWO_LINES[1]]  # the second run has one card, so "Step two" stays


@BOTH_MODES
@pytest.mark.parametrize("first, second", [
    (_spec("calloutCard", title="", content=CLOSING), _spec("keyTakeaways", items=[CLOSING])),
    (_spec("headlineCard", title=CLOSING), _spec("calloutCard", title="", content=CLOSING)),
], ids=["callout-and-takeaways", "headline-and-callout"])
def test_a_short_line_in_two_whole_cards_shows_once(mode, first, second):
    components = _build(mode, [TWO_LINES[0], CLOSING], [_spec("stepCard", title=TWO_BARE[0]), first, second])
    assert _all_text(components).count(CLOSING) == 1, components


@BOTH_MODES
def test_figures_with_the_same_label_and_different_values_both_stay(mode):
    lines = ["Revenue: 42 dollars", "Revenue: 99 dollars"]
    specs = [_spec("statCard", label="Revenue", value=v) for v in ("42 dollars", "99 dollars")]
    components = _build(mode, lines, specs)
    assert [c["props"]["value"] for c in components if c["type"] == "statCard"] == ["42 dollars", "99 dollars"], components


@BOTH_MODES
def test_links_with_the_same_title_and_different_urls_both_stay(mode):
    urls = ["https://example.com/first", "https://example.com/second"]
    specs = [_spec("linkPreview", url=u, title="Read the docs") for u in urls]
    components = _build(mode, [f"Read the docs {u}" for u in urls], specs)
    assert [c["props"]["url"] for c in components if c["type"] == "linkPreview"] == urls, components
