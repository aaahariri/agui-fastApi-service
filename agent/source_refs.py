"""
Source references: which source block a built component came from.

The service copies text word for word, so a component's text is found in the request's block texts
(whitespace aside). A paragraph, heading or list match is reported as UTF-16 offsets into the block text the
request carried. A table, a figure, a text that sits in another block kind, or a text found more than
once in one block gets a block-level reference (offsets null). A text found in several blocks is
ambiguous and contributes no reference.
"""

import re
from typing import TYPE_CHECKING

from pydantic import BaseModel

from a2ui_generator import A2UIComponent
from section_orchestrator import _contains, _fold, _key, _leaf_strings, _record_texts

if TYPE_CHECKING:
    from section_api import SourceBlock

OFFSET_KINDS = frozenset({"paragraph", "heading", "orderedList", "bulletList"})
BLOCK_LEVEL_TYPES = frozenset({"dataTable", "figureBlock"})
MIN_LEAF_CHARS = 2


class SourceRef(BaseModel):
    block_id: str
    start: int | None = None
    end: int | None = None


def _pattern(text: str) -> re.Pattern[str]:
    """Whole-word match of `text` with any whitespace run standing in for each space."""
    return re.compile(r"(?<!\w)" + r"\s+".join(re.escape(t) for t in text.split()) + r"(?!\w)")


def _utf16(text: str, index: int) -> int:
    return len(text[:index].encode("utf-16-le")) // 2


def _leaves(component: A2UIComponent) -> list[str]:
    """Distinct display strings of a component (a figure: its item labels), in order."""
    if component.type == "figureBlock":
        spec = component.props.get("spec")
        items = spec.get("items") if isinstance(spec, dict) else None
        raw = [i["label"] for i in items if isinstance(i, dict) and isinstance(i.get("label"), str)] if isinstance(items, list) else []
    else:
        raw = _leaf_strings(component.props)
    return list(dict.fromkeys(t for s in raw if len(t := " ".join(s.split())) >= MIN_LEAF_CHARS))


def _heading_refs(component: A2UIComponent, blocks: "list[SourceBlock]") -> list[SourceRef]:
    key = _key(str(component.props.get("text", "")))
    hits = [b for b in blocks if b.kind == "heading" and key and _key(b.text) == key]
    return [SourceRef(block_id=hits[0].id, start=0, end=_utf16(hits[0].text, len(hits[0].text)))] if len(hits) == 1 else []


def _holding_all(leaves: list[str], blocks: "list[SourceBlock]") -> list[SourceRef]:
    patterns = [_pattern(t) for t in leaves]
    return [SourceRef(block_id=b.id) for b in blocks if patterns and all(p.search(b.text) for p in patterns)]


def _leaf_ref(leaf: str, blocks: "list[SourceBlock]") -> SourceRef | None:
    pattern = _pattern(leaf)
    hits = [(b, m) for b in blocks for m in pattern.finditer(b.text)]
    if len(hits) == 1 and hits[0][0].kind in OFFSET_KINDS:
        block, match = hits[0]
        return SourceRef(block_id=block.id, start=_utf16(block.text, match.start()), end=_utf16(block.text, match.end()))
    owners = {b.id for b, _ in hits}
    return SourceRef(block_id=hits[0][0].id) if len(owners) == 1 else None  # one block: block-level; several: ambiguous


def _merge(refs: list[SourceRef], blocks: "list[SourceBlock]") -> list[SourceRef]:
    """Block order, then start; touching or overlapping ranges join; a block-level reference absorbs the block's ranges."""
    block_level = {r.block_id for r in refs if r.start is None}
    out: list[SourceRef] = []
    for block in blocks:
        if block.id in block_level:
            out.append(SourceRef(block_id=block.id))
            continue
        for ref in sorted((r for r in refs if r.block_id == block.id), key=lambda r: r.start or 0):
            last = out[-1] if out and out[-1].block_id == block.id else None
            if last is not None and last.end is not None and ref.start is not None and ref.end is not None and ref.start <= last.end + 1:
                last.end = max(last.end, ref.end)
            else:
                out.append(ref.model_copy())
    return out


def component_refs(component: A2UIComponent, blocks: "list[SourceBlock]") -> list[SourceRef]:
    """The source references of one built component (empty when it cannot be placed)."""
    if component.type == "heading" and (refs := _heading_refs(component, blocks)):
        return refs
    if component.type == "comparisonTable":
        # Reason: the headers can be labels the source does not have, so a row is what names a block.
        rows = [_fold(text) for text in _record_texts(component)]
        texts = {b.id: _fold(b.text) for b in blocks if b.kind != "heading"}
        whole = [i for i, text in texts.items() if any(_contains(text, row) for row in rows)]
        return [SourceRef(block_id=i) for i in whole or [i for i, text in texts.items() if text and any(_contains(row, text) for row in rows)]]
    leaves = _leaves(component)
    if component.type in BLOCK_LEVEL_TYPES:
        return _holding_all(leaves, blocks)
    return _merge([r for leaf in leaves if (r := _leaf_ref(leaf, blocks))], blocks)
