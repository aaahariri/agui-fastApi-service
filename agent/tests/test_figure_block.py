"""figureBlock: built by build_a2ui_component and carried through the section pipeline."""

import pytest

from llm_orchestrator import build_a2ui_component
from prompts import FIGURE_KINDS


def _spec(kind: str = "bar", items: list | None = None) -> dict:
    return {
        "component_type": "figureBlock",
        "zone": "content",
        "props": {
            "width_hint": "full",
            "title": "Events per quarter",
            "caption": "Figure 1",
            "spec": {
                "kind": kind,
                "title": "Events per quarter",
                "takeaway": "Q2 leads",
                "items": items if items is not None else [{"label": "Q1", "value": 4}, {"label": "Q2", "value": 9}],
            },
        },
    }


def test_figure_kinds_match_the_prompt_list():
    assert FIGURE_KINDS == {"bar", "line", "flow", "funnel"}


@pytest.mark.parametrize("kind", sorted({"bar", "line", "flow", "funnel"}))
def test_figure_block_is_built_for_every_prompt_kind(kind):
    component = build_a2ui_component(_spec(kind), {})
    assert component is not None and component.type == "figureBlock"
    assert component.props["spec"]["kind"] == kind
    assert component.props["spec"]["items"] == [{"label": "Q1", "value": 4}, {"label": "Q2", "value": 9}]
    assert component.props["title"] == "Events per quarter"


def test_type_name_is_matched_case_insensitively():
    spec = {**_spec(), "component_type": "FigureBlock"}
    assert build_a2ui_component(spec, {}).type == "figureBlock"
    spec["component_type"] = "figureblock"
    assert build_a2ui_component(spec, {}).type == "figureBlock"


@pytest.mark.parametrize("bad", [
    _spec("pie"),
    _spec(items=[{"label": "only one", "value": 1}]),
    _spec(items=[{"value": 1}, {"value": 2}]),
    {**_spec(), "props": {"title": "T"}},
    {**_spec(), "props": {"title": "T", "spec": "not an object"}},
])
def test_invalid_figure_is_skipped(bad):
    assert build_a2ui_component(bad, {}) is None
