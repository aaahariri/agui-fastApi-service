"""Source references: which source blocks (and UTF-16 ranges) a built component came from."""

from a2ui_generator import A2UIComponent
from generate_helpers import blk
from section_api import SourceBlock
from source_refs import SourceRef, component_refs


def _blocks(*raw: dict) -> list[SourceBlock]:
    return [SourceBlock(**b) for b in raw]


def _callout(content: str, title: str = "") -> A2UIComponent:
    return A2UIComponent(type="calloutCard", id="c", props={"title": title, "content": content})


def test_paragraph_text_maps_to_its_offsets():
    blocks = _blocks(blk("p1", "paragraph", "First sentence of the paragraph. Second sentence of the paragraph."))
    refs = component_refs(_callout("Second sentence of the paragraph."), blocks)
    assert refs == [SourceRef(block_id="p1", start=33, end=66)]


def test_offsets_are_utf16_code_units():
    text = "\U0001F600 emoji first. Target sentence has four words."  # the emoji is 2 UTF-16 units, 1 code point
    refs = component_refs(_callout("Target sentence has four words."), _blocks(blk("p1", "paragraph", text)))
    assert refs == [SourceRef(block_id="p1", start=16, end=len(text.encode("utf-16-le")) // 2)]


def test_whitespace_differences_do_not_break_the_match():
    blocks = _blocks(blk("p1", "paragraph", "alpha beta\ngamma  delta epsilon"))
    refs = component_refs(_callout("alpha beta gamma delta epsilon"), blocks)
    assert refs == [SourceRef(block_id="p1", start=0, end=31)]


def test_heading_component_maps_to_the_whole_heading_block():
    blocks = _blocks(blk("h", "heading", "Market size:", 2), blk("p", "paragraph", "Market size is large and growing fast."))
    heading = A2UIComponent(type="heading", id="h", props={"text": "Market size", "level": 2})
    assert component_refs(heading, blocks) == [SourceRef(block_id="h", start=0, end=12)]


def test_sentence_repeated_in_two_blocks_is_ambiguous_and_empty():
    blocks = _blocks(blk("a", "paragraph", "Same sentence appears here."), blk("b", "paragraph", "Same sentence appears here."))
    assert component_refs(_callout("Same sentence appears here."), blocks) == []


def test_sentence_repeated_inside_one_block_gets_a_block_level_reference():
    blocks = _blocks(blk("a", "paragraph", "Same sentence appears here. Other words. Same sentence appears here."))
    assert component_refs(_callout("Same sentence appears here."), blocks) == [SourceRef(block_id="a", start=None, end=None)]


def test_text_found_in_a_list_block_maps_to_its_offsets():
    blocks = _blocks(blk("l", "bulletList", "first item of the list\nsecond item of the list"))
    assert component_refs(_callout("second item of the list"), blocks) == [SourceRef(block_id="l", start=23, end=46)]


def test_list_offsets_stay_correct_with_nested_and_continuation_lines():
    text = "Sign the lease\nbefore March 15\nOrder machines\ngrinder burr\nHire baristas"
    blocks = _blocks({**blk("l", "orderedList", text), "line_depths": [0, None, 0, 1, 0]})
    assert component_refs(_callout("Sign the lease before March 15"), blocks) == [SourceRef(block_id="l", start=0, end=30)]
    assert component_refs(_callout("grinder burr"), blocks) == [SourceRef(block_id="l", start=text.index("grinder burr"), end=text.index("grinder burr") + 12)]


def test_card_built_from_two_paragraphs_references_both_in_source_order():
    blocks = _blocks(blk("a", "paragraph", "Alpha sentence one here."), blk("b", "paragraph", "Beta sentence two here."))
    card = A2UIComponent(type="keyTakeaways", id="k", props={"title": "", "items": ["Beta sentence two here.", "Alpha sentence one here."]})
    assert [r.block_id for r in component_refs(card, blocks)] == ["a", "b"]


def test_table_component_gets_a_block_level_reference_to_the_table_block():
    table = "| Region | Revenue |\n| --- | --- |\n| North | 42 |\n| South | 17 |"
    blocks = _blocks(blk("t", "dataTable", table), blk("p", "paragraph", "North grew by 42 percent this year."))
    comp = A2UIComponent(type="dataTable", id="t", props={"headers": ["Region", "Revenue"], "rows": [["North", "42"], ["South", "17"]]})
    assert component_refs(comp, blocks) == [SourceRef(block_id="t", start=None, end=None)]


def test_table_with_no_matching_block_has_an_empty_reference():
    comp = A2UIComponent(type="dataTable", id="t", props={"headers": ["A"], "rows": [["zzz"]]})
    assert component_refs(comp, _blocks(blk("p", "paragraph", "nothing relevant"))) == []


def _figure(labels: list[str]) -> A2UIComponent:
    spec = {"kind": "bar", "title": "T", "items": [{"label": label, "value": n + 1} for n, label in enumerate(labels)]}
    return A2UIComponent(type="figureBlock", id="f", props={"title": "T", "spec": spec})


def test_figure_gets_a_block_level_reference_to_the_block_holding_its_labels():
    blocks = _blocks(blk("p", "paragraph", "Sales by region: North, South and West."), blk("q", "paragraph", "Unrelated."))
    assert component_refs(_figure(["North", "South", "West"]), blocks) == [SourceRef(block_id="p")]


def test_figure_with_no_matching_block_has_an_empty_reference():
    assert component_refs(_figure(["North", "South"]), _blocks(blk("p", "paragraph", "Nothing here."))) == []
