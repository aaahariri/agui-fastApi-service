"""build_a2ui_component accepts the prop shapes gpt-5.6-luna emits (captured from real section answers, 2026-10-17)."""
import pytest

from llm_orchestrator import build_a2ui_component, expand_component_specs

ANALYSIS = {"title": "تقرير"}
DESC = "تواصل مع مكاتب المحاماة والشركات الاستشارية في السعودية لفهم احتياجاتهم وتحدياتهم."
EXTRA = "واستفسر عن الميزات التي يرغبون في رؤيتها، وكيف يمكن تحسين تجربتهم الحالية."
SENT = "ومع ذلك، قد تواجه الفكرة منافسة من الشركات المحلية والدولية التي تقدم خدمات مماثلة."


def build(component_type: str, props: dict):
    return build_a2ui_component({"component_type": component_type, "props": props}, ANALYSIS)


def text_of(component) -> str:
    return " ".join(str(v) for v in component.props.values() if isinstance(v, str))


def test_step_card_content_list_becomes_description():
    c = build("stepCard", {"title": "إجراء مقابلات", "content": [DESC, EXTRA], "width_hint": "full"})
    assert c is not None and c.props["description"] == f"{DESC} {EXTRA}" and c.props["stepNumber"] == 1


def test_step_card_content_string_and_additional_content():
    c = build("stepCard", {"step": 2, "title": "t", "content": DESC, "additional_content": EXTRA})
    assert c.props["stepNumber"] == 2 and c.props["description"] == f"{DESC} {EXTRA}"


def test_step_card_description_plus_detail():
    c = build("stepCard", {"title": "t", "description": DESC, "detail": EXTRA})
    assert c.props["description"] == f"{DESC} {EXTRA}"


def test_step_card_description_none_falls_back_to_content():
    c = build("stepCard", {"title": "t", "description": None, "content": DESC})
    assert c.props["description"] == DESC


def test_step_card_title_only_keeps_its_text():
    c = build("stepCard", {"title": "تحليل السوق", "description": None})
    assert c is not None and "تحليل السوق" in text_of(c)


def test_headline_card_title_and_content_uses_content_as_summary():
    c = build("headlineCard", {"title": "مؤشرات الجدوى", "content": SENT, "sentiment": "positive"})
    assert c.type.endswith("eadlineCard") and c.props["title"] == "مؤشرات الجدوى" and c.props["summary"] == SENT


def test_headline_card_content_only_keeps_text_without_dropping():
    c = build("headlineCard", {"content": SENT, "width_hint": "half"})
    assert c is not None and SENT in text_of(c)


def test_headline_card_headline_key():
    c = build("headlineCard", {"title": "البدائل", "headline": SENT, "sentiment": "neutral"})
    assert c is not None and "البدائل" in text_of(c) and SENT in text_of(c)


def test_quote_card_without_author_keeps_text_and_title():
    c = build("quoteCard", {"title": "التحديد", "content": SENT})
    assert c is not None and "التحديد" in text_of(c) and SENT in text_of(c)
    assert "author" not in c.props or c.props["author"]


def test_quote_card_quote_key_without_author():
    c = build("quoteCard", {"title": "التحديد", "quote": SENT})
    assert c is not None and SENT in text_of(c)


def test_quote_card_with_author_stays_quote():
    c = build("quoteCard", {"quote": SENT, "author": "فلان"})
    assert c.props["author"] == "فلان"


def test_callout_content_list_is_joined():
    c = build("calloutCard", {"title": "ت", "content": [DESC, EXTRA]})
    assert c.props["content"] == f"{DESC} {EXTRA}"


def test_callout_none_title_and_text_alias():
    c = build("calloutCard", {"title": None, "text": DESC})
    assert c.props["title"] == "" and c.props["content"] == DESC


def test_callout_title_only_keeps_title_text():
    c = build("calloutCard", {"title": "واعد"})
    assert c is not None and "واعد" in text_of(c)


def test_stat_card_with_sentence_value_becomes_text_card_not_a_stat():
    c = build("statCard", {"title": None, "value": SENT, "label": None})
    assert c is not None and SENT in text_of(c)
    c = build("statCard", {"title": "مؤشرات الجدوى", "label": "مؤشرات الجدوى", "value": SENT})
    assert c is not None and SENT in text_of(c) and "مؤشرات الجدوى" in text_of(c)


def test_stat_card_real_figure_stays_stat():
    c = build("statCard", {"label": "النمو", "value": "9٪"})
    assert c.type.endswith("tatCard") and c.props["value"] == "9٪"


def test_profile_card_without_name_keeps_text():
    c = build("profileCard", {"title": "المؤسس", "bio": SENT})
    assert c is not None and SENT in text_of(c)


def test_tldr_content_list_and_none_props():
    c = build("tldr", {"content": [DESC, EXTRA]})
    assert c is not None and DESC[:20] in text_of(c)
    assert build_a2ui_component({"component_type": "calloutCard", "props": None}, ANALYSIS) is None


def test_nothing_to_build_returns_none_and_logs(caplog):
    with caplog.at_level("WARNING"):
        assert build("calloutCard", {"title": None, "content": []}) is None
    assert "SKIP" in caplog.text


def test_vs_card_without_items_keeps_its_text():
    c = build("vsCard", {"title": "فرصة التميّز", "content": SENT})
    assert c is not None and "فرصة التميّز" in text_of(c) and SENT in text_of(c)


STEPS = [
    "Sign the lease for the kiosk location by March 15.",
    "Order the espresso machine and grinders (8-week lead time).",
    "Hire and train two baristas in April.",
    "Run a soft opening for nearby offices in the first week of May.",
    "Hold the public grand opening on May 20.",
]
SOURCE = "\n".join(f"{n}. {t}" for n, t in enumerate(STEPS, 1))
# The web app renumbers runs of stepCards (lib/visualize/build-merge.ts), so the service only numbers inside one split.


def build_all(*specs: dict, source: str | None = SOURCE) -> list:
    """The pipeline's own order: expand batched specs, then build each (with the section source, as both modes do)."""
    analysis = {**ANALYSIS, **({"source_text": source} if source is not None else {})}
    return [c for s in expand_component_specs(list(specs)) if (c := build_a2ui_component(s, analysis))]


def step_spec(**props) -> dict:
    return {"component_type": "stepCard", "zone": "content", "priority": "high", "props": props}


def step_texts(components: list) -> list[tuple[int, str]]:
    return [(c.props["stepNumber"], c.props["title"]) for c in components if c.type.endswith("tepCard")]


def shown(components: list) -> str:
    return " ".join(str(c.props) for c in components)


# --- observed from a real model (gpt-5.6-luna on Codex, 2026-12-05): {"steps": [str, str], "width_hint": "half"}

def test_step_card_steps_array_of_strings_becomes_one_numbered_card_per_step():
    built = build_all(step_spec(steps=STEPS[:2], width_hint="half"))
    assert step_texts(built) == [(1, STEPS[0]), (2, STEPS[1])]


def test_each_split_is_numbered_from_one_the_app_renumbers_runs():
    built = build_all(step_spec(steps=STEPS[:2]), step_spec(steps=STEPS[2:4]))
    assert step_texts(built) == [(1, STEPS[0]), (2, STEPS[1]), (1, STEPS[2]), (2, STEPS[3])]


def test_plain_step_cards_keep_their_own_number():
    built = build_all(step_spec(title="a", description=DESC), step_spec(step=4, title="b", description=EXTRA))
    assert [(c.props["stepNumber"], c.props["title"]) for c in built] == [(1, "a"), (4, "b")]


# --- robustness cases: shapes a model could return (none observed yet)

def test_robustness_step_card_items_key_with_strings():
    assert step_texts(build_all(step_spec(items=STEPS[:3]))) == list(enumerate(STEPS[:3], 1))


def test_robustness_step_card_steps_array_of_objects_keeps_title_and_description():
    steps = [{"title": "Lease", "description": STEPS[0]}, {"title": "Machine", "text": STEPS[1]}, {"description": STEPS[2]}]
    built = build_all(step_spec(steps=steps))
    assert [(c.props["stepNumber"], c.props["title"], c.props["description"]) for c in built] == [
        (1, "Lease", STEPS[0]), (2, "Machine", STEPS[1]), (3, STEPS[2], ""),
    ]


def test_robustness_numbered_text_in_one_field_is_split_into_steps():
    for key in ("text", "content", "description"):
        assert step_texts(build_all(step_spec(**{key: SOURCE}))) == list(enumerate(STEPS, 1)), key
    parenthesised = "\n".join(f"{n}) {t}" for n, t in enumerate(STEPS[:2], 1))
    assert step_texts(build_all(step_spec(text=parenthesised))) == [(1, STEPS[0]), (2, STEPS[1])]


def test_robustness_step_prefix_markers_are_stripped():
    text = "\n".join(f"Step {n}: {t}" for n, t in enumerate(STEPS[:3], 1))
    assert step_texts(build_all(step_spec(text=text))) == list(enumerate(STEPS[:3], 1))


AR_STEPS = ["وقّع عقد الإيجار قبل ١٥ مارس.", "اطلب ماكينة الإسبريسو والمطاحن.", "وظّف باريستا في أبريل."]


@pytest.mark.parametrize("marker", ["{n}. ", "{n}- ", "{n}) ", "الخطوة {n}: "])
def test_arabic_numbered_list_with_arabic_indic_markers(marker):
    digits = str.maketrans("123", "\u0661\u0662\u0663")
    text = "\n".join(marker.format(n=n).translate(digits) + t for n, t in enumerate(AR_STEPS, 1))
    assert step_texts(build_all(step_spec(text=text), source=text)) == list(enumerate(AR_STEPS, 1))
    assert step_texts(build_all(step_spec(steps=[marker.format(n=n).translate(digits) + t for n, t in enumerate(AR_STEPS, 1)]), source=text)) == list(enumerate(AR_STEPS, 1))


def test_leading_year_or_amount_is_not_a_marker():
    items = ["2026. is the year of the plan", "- 5% is the margin", "10 baristas are hired"]
    assert [t for _, t in step_texts(build_all(step_spec(steps=items), source="\n".join(items)))] == items


def test_two_lines_without_markers_are_one_step():
    text = f"{STEPS[0]}\nThe landlord signs the same day."
    built = build_all(step_spec(text=text), source=text)
    assert len(built) == 1 and "landlord" in shown(built) and STEPS[0] in shown(built)


def test_wrapped_line_joins_the_step_it_continues():
    text = f"1. {STEPS[0]}\n   The landlord signs the same day.\n2. {STEPS[1]}"
    built = build_all(step_spec(text=text), source=text)
    assert [n for n, _ in step_texts(built)] == [1, 2] and "landlord" in built[0].props["title"]


# --- B1: the wrapper card's own text survives a split

def test_split_keeps_wrapper_title_and_description_as_a_callout_first():
    built = build_all(step_spec(title="Opening plan", description="Do these in order.", steps=STEPS[:2]), source=f"Opening plan\nDo these in order.\n{SOURCE}")
    assert built[0].type.endswith("alloutCard") and "Opening plan" in shown(built[:1]) and "Do these in order." in shown(built[:1])
    assert step_texts(built[1:]) == [(1, STEPS[0]), (2, STEPS[1])]


def test_text_before_the_first_marker_is_kept():
    text = f"Follow these steps:\n{SOURCE}"
    built = build_all(step_spec(text=text), source=text)
    assert "Follow these steps:" in shown(built[:1]) and step_texts(built[1:]) == list(enumerate(STEPS, 1))


# --- malformed cards keep their text, never style values (B2) and never log content (S6)

def test_malformed_step_card_keeps_every_source_text_and_logs_only_keys(caplog):
    props = {"checklist": [{"label": STEPS[0]}, STEPS[1]], "width_hint": "full"}
    with caplog.at_level("WARNING"):
        built = build_all(step_spec(**props))
    assert len(built) == 1 and STEPS[0] in shown(built) and STEPS[1] in shown(built) and "width_hint" not in built[0].props
    assert "checklist" in caplog.text and STEPS[0] not in caplog.text


@pytest.mark.parametrize("component_type, props", [
    ("calloutCard", {"variant": "warning", "color": "blue", "style": "compact"}),
    ("stepCard", {"step_number": "3", "color": "primary"}),
    ("quoteCard", {"theme": "dark", "align": "center"}),
    ("bulletList", {"marker": "disc", "density": "compact"}),
])
def test_style_values_are_never_shown_as_text(component_type, props, caplog):
    with caplog.at_level("WARNING"):
        assert build_all({"component_type": component_type, "props": props}, source=SOURCE) == []
        assert build_all({"component_type": component_type, "props": props}, source=None) == []
    assert "SKIP" in caplog.text


def test_without_a_source_only_texts_of_three_words_or_more_are_kept():
    props = {"details": "warning", "extra": SENT}
    built = build_all({"component_type": "calloutCard", "props": props}, source=None)
    assert len(built) == 1 and SENT in shown(built) and "warning" not in built[0].props["content"]


def test_text_not_in_the_source_is_not_kept_even_when_long():
    built = build_all({"component_type": "calloutCard", "props": {"details": "a long invented sentence here", "more": SENT}}, source=SENT)
    assert len(built) == 1 and "invented" not in shown(built) and SENT in shown(built)


@pytest.mark.parametrize("component_type, props, texts", [
    ("calloutCard", {"details": SENT}, [SENT]),
    ("quoteCard", {"passage": SENT}, [SENT]),
    ("bulletList", {"points": [DESC, EXTRA]}, [DESC, EXTRA]),
])
def test_other_text_components_keep_unknown_shapes_as_text(component_type, props, texts):
    built = build_all({"component_type": component_type, "props": props}, source="\n".join(texts))
    assert len(built) == 1 and all(t in str(built[0].props) for t in texts)


def test_skip_warnings_log_key_counts_and_truncated_keys_never_content(caplog):
    props = {"k" * 80: SENT, "b": 1, "c": 2, "d": 3, "e": 4}
    with caplog.at_level("WARNING"):
        build_all({"component_type": "metricRow", "props": {"label": SENT}}, {"component_type": "statCard", "props": {"foo": 1}},
                  {"component_type": "vsCard", "props": {"zzz": 1}}, {"component_type": "linkPreview", "props": {"url": "javascript:" + SENT}},
                  {"component_type": "calloutCard", "props": props}, source="nothing")
    assert SENT not in caplog.text and "k" * 33 not in caplog.text and "5 keys" in caplog.text


# --- R1: a style value is never shown even when the source contains the word (whole words, 3+ words always)

STYLE_SOURCE = "We need more information before launch. The blue team leads the compact layout work. The primary risk is cost."


@pytest.mark.parametrize("component_type, props", [
    ("calloutCard", {"color": "blue", "style": "compact"}),
    ("calloutCard", {"variant": "info"}),
    ("stepCard", {"step_number": "3", "color": "primary"}),
    ("quoteCard", {"theme": "blue team"}),
])
def test_style_values_found_in_the_source_are_still_not_shown(component_type, props):
    assert build_all({"component_type": component_type, "props": props}, source=STYLE_SOURCE) == []


def test_a_sourced_sentence_is_kept_but_only_as_whole_words():
    props = {"details": "The blue team leads the compact layout work.", "variant": "info", "other": "team leads the comp"}
    (built,) = build_all({"component_type": "calloutCard", "props": props}, source=STYLE_SOURCE)
    assert built.props["content"] == "The blue team leads the compact layout work."


# --- N3 / N4 / N5

def test_text_after_the_list_in_a_detail_field_follows_the_steps():
    built = build_all(step_spec(text=SOURCE, detail="Budget is 20k."), source=f"{SOURCE}\nBudget is 20k.")
    assert step_texts(built[:-1]) == list(enumerate(STEPS, 1))
    assert built[-1].type.endswith("alloutCard") and "Budget is 20k." in shown(built[-1:])


def test_dash_lines_between_numbered_steps_are_the_description_of_the_step_above():
    text = f"1. {STEPS[0]}\n- buy cups\n- buy milk\n2. {STEPS[1]}"
    built = build_all(step_spec(text=text), source=text)
    assert step_texts(built)[1] == (2, STEPS[1]) and len(built) == 2
    assert built[0].props["title"] == STEPS[0] and built[0].props["description"] == "buy cups\nbuy milk"


def test_robustness_titled_step_card_with_a_numbered_description_splits_and_keeps_the_title():
    built = build_all(step_spec(title="Opening plan", description="1. Sign lease\n2. Hire staff"), source="Opening plan\n1. Sign lease\n2. Hire staff")
    assert built[0].type.endswith("alloutCard") and "Opening plan" in shown(built[:1])
    assert step_texts(built[1:]) == [(1, "Sign lease"), (2, "Hire staff")]


def test_robustness_titled_step_card_with_a_multi_line_dash_description_stays_one_step():
    built = build_all(step_spec(title="Shop", description="- buy cups\n- buy milk"), source="Shop\n- buy cups\n- buy milk")
    assert len(built) == 1 and built[0].type.endswith("tepCard")


# --- a title that repeats the card's own text is dropped (seen: a callout with the same Arabic sentence as title and content)

CLOSING = "نتوقع الوصول إلى نقطة التعادل في الشهر التاسع."
TITLE_SENTENCE = "Break-even is expected in month nine."
LONGER = f"{TITLE_SENTENCE} We assume 230 cups a day."


def test_callout_title_equal_to_content_is_dropped():
    c = build("calloutCard", {"title": CLOSING, "content": CLOSING})
    assert c.props["title"] == "" and c.props["content"] == CLOSING


def test_callout_title_equal_after_folding_case_punctuation_and_spacing_is_dropped():
    c = build("calloutCard", {"title": "break even is  expected in month nine", "content": TITLE_SENTENCE})
    assert c.props["title"] == "" and c.props["content"] == TITLE_SENTENCE


def test_callout_content_starting_with_the_full_title_sentence_drops_the_title():
    c = build("calloutCard", {"title": TITLE_SENTENCE, "content": LONGER})
    assert c.props["title"] == "" and c.props["content"] == LONGER


def test_short_label_title_above_a_longer_sentence_stays():
    c = build("calloutCard", {"title": "Break-even", "content": LONGER})
    assert c.props["title"] == "Break-even" and c.props["content"] == LONGER
    c = build("calloutCard", {"title": "Break-even is expected", "content": LONGER})  # a prefix that is not a full sentence
    assert c.props["title"] == "Break-even is expected"


def test_text_card_fallback_does_not_repeat_title_as_content():
    c = build("statCard", {"title": SENT, "value": SENT})
    assert c.props["content"] == SENT and c.props["title"] == ""


def test_headline_summary_equal_or_starting_with_the_title_is_trimmed():
    c = build("headlineCard", {"title": TITLE_SENTENCE, "summary": TITLE_SENTENCE.upper()})
    assert c.props["summary"] == ""
    c = build("headlineCard", {"title": TITLE_SENTENCE, "summary": LONGER})
    assert c.props["title"] == TITLE_SENTENCE and c.props["summary"] == "We assume 230 cups a day."
    c = build("headlineCard", {"title": "Break-even", "summary": LONGER})
    assert c.props["summary"] == LONGER


def test_step_description_repeating_the_title_is_trimmed_but_a_real_description_stays():
    c = build("stepCard", {"title": STEPS[0], "description": STEPS[0]})
    assert c.props["description"] == ""
    c = build("stepCard", {"title": STEPS[0], "description": f"{STEPS[0]} The landlord signs the same day."})
    assert c.props["description"] == "The landlord signs the same day."
    c = build("stepCard", {"title": "Lease", "description": STEPS[0]})
    assert c.props["description"] == STEPS[0]
