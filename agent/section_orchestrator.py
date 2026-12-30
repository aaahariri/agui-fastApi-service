"""
Section-by-section orchestration for long structured reports.

The single-shot orchestrator (llm_orchestrator.orchestrate_dashboard_with_llm)
is a *condenser* told to stay within 15-25 components, so a 10-section / 75k-char
report keeps ~3% of its text and drops every heading. For long structured reports
that is content loss, not visualization.

This module keeps the LLM-driven visual components but makes coverage a
property of the pipeline instead of a prompt hope:

1. Split the markdown on `## ` headings.
2. Emit a deterministic `heading` component per section (never LLM-dependent). Sub-headings and headings inside a
   pseudo-chunk are heading components too; card copies of any heading are removed by `strip_heading_copies`.
3. Run the component-selection LLM per section (bounded concurrency) with a
   "represent every item" instruction.
4. Deterministic coverage guard: uncovered source items that carry evidence
   (numbers, %, currency, dates, URLs, named entities) are appended verbatim;
   the remaining uncovered items are appended in full as a bulletList.
"""

import asyncio
import re
from collections import Counter
from itertools import groupby
from typing import Any, AsyncGenerator, Awaitable, Callable

from a2ui_generator import A2UIComponent
from figures import find_figure, read_figures
from logger import logger
from prompts import VERBATIM_COPY_RULE

# Documents with at least this many H2 sections take the section path (routing by
# structure, not length, so a concise report keeps every heading).
MIN_SECTIONS = 4
# Docs without that structure: above PSEUDO_MIN_CHARS they are split on paragraph
# boundaries into ~PSEUDO_CHUNK_CHARS pseudo-sections (lossless); above MAX_INPUT_CHARS
# they are rejected.
PSEUDO_MIN_CHARS = 30000
PSEUDO_CHUNK_CHARS = 7000
MAX_INPUT_CHARS = 120000
MAX_CONCURRENCY = 4
# A source line counts as "covered" only when its exact text (markdown and a trailing colon aside) is
# inside one component text leaf. Lines shorter than this many words are labels / values: they must be a
# whole leaf (or open one), never a fragment of a longer sentence.
MIN_SUBSTRING_WORDS = 4

SECTION_INSTRUCTIONS = f"""

## THIS IS ONE SECTION OF A LARGER REPORT (overrides the size ranges above)

{VERBATIM_COPY_RULE}
- The section heading is already rendered separately. Do NOT repeat it.
- Use as many components as needed to hold all the text of this section; no component-count limit applies.

### Structure the section into cards (this replaces any earlier "collapse", "1-2 components" or "at least N types" advice)
Read the section top to bottom. Every line goes into exactly one component, in source order; pick the card by what the text IS:
- A figure with its label (a number, percentage, currency amount, count) -> one statCard for each: `value` = the figure as written (the finding, not the size of the sample), `label` = the whole sentence, or the short label next to the figure. A line like "Revenue: 90,000 SAR" is always its own statCard, never a list item. A sentence whose point is a share, a growth rate, a price or a total is a statCard, not a calloutCard.
- A key judgement, verdict, warning or recommendation sentence -> calloutCard: the sentence goes in `content`, the label line directly above it goes in `title`.
- 3 to 5 short parallel items (a list of strengths, risks, criteria, recommendations; also ranked lists and numbered findings) -> keyTakeaways: one source item per entry in `items`, the label line above as `title`.
- A numbered list of steps or actions -> stepCard, one per step (any number in a row; not for ranked lists or findings; unnumbered action items or to-dos are not steps; a `-` bullet list is never steps). Nested `-` lines under a numbered step go in that step's `description`, one per line, never in a stepCard of their own. Quotes with a named speaker -> quoteCard. A table -> dataTable.
- Advantages and disadvantages (pros and cons, strengths and weaknesses) -> one proConItem for each side. Dated events or milestones -> timelineEvent, one per event. Two or more options described on the same points (price, coverage, speed) -> comparisonTable. These win over statCard, keyTakeaways and calloutCard.
- Markdown headings (`#`, `##`, `###` lines) are shown separately: do not copy them into any card. A short label line (not a markdown heading) followed by text becomes the `title` of the card that holds that text. Give sibling cards of one group the same shape: all titled or all untitled.
- A paragraph of explanation -> a calloutCard or tldr holding the paragraph; a list that fits no card above -> bulletList (text unchanged).
- Use the card type that fits each piece: numbers -> statCard, steps -> stepCard, short parallel items -> keyTakeaways, a key judgement -> calloutCard; avoid using one type for everything.
- Choose each card by its text; variety follows from the content, so do not pick a type to reach a count.
- Fill only props the component defines; put the source words in those props.
"""

SelectFn = Callable[[dict, dict, str, str], Awaitable[list[dict]]]


def split_report(markdown: str) -> tuple[str, list[tuple[str, str]]]:
    """Return (preamble, [(section_title, section_body)]) split on `## ` lines."""
    parts = re.split(r"^##\s+(.+?)\s*$", markdown, flags=re.MULTILINE)
    preamble = parts[0]
    sections = [(parts[i].strip(), parts[i + 1].strip()) for i in range(1, len(parts) - 1, 2)]
    return preamble, sections


class InputTooLongError(ValueError):
    """Document exceeds MAX_INPUT_CHARS."""


def split_pseudo_sections(markdown: str, limit: int = PSEUDO_CHUNK_CHARS) -> list[str]:
    """Split on blank lines into chunks of ~limit chars (an oversize paragraph stays whole). Lossless."""
    chunks: list[str] = []
    current = ""
    for para in markdown.split("\n\n"):
        if current and len(current) + len(para) + 2 > limit:
            chunks.append(current)
            current = para
        else:
            current = f"{current}\n\n{para}" if current else para
    if current.strip():
        chunks.append(current)
    return chunks


def should_use_section_path(markdown: str) -> bool:
    """True for >=4 `##` sections, or any doc long enough to need lossless pseudo-sectioning."""
    if len(markdown) > MAX_INPUT_CHARS:
        raise InputTooLongError(
            f"Document is {len(markdown)} chars (limit {MAX_INPUT_CHARS}); split it into smaller documents."
        )
    _, sections = split_report(markdown)
    return len(sections) >= MIN_SECTIONS or len(markdown) > PSEUDO_MIN_CHARS


# Props that never show as text; every other string (URLs included) counts as covered source text.
_NON_TEXT_KEYS = frozenset({"type", "id", "zone", "trend", "changeType", "level", "sentiment"})
_TRAILING_COLON_RE = re.compile(r"\s*[:\uff1a]+\s*$")


def _key(text: str) -> str:
    """Comparison form of a text: markdown syntax, whitespace runs and a trailing colon removed."""
    return _TRAILING_COLON_RE.sub("", " ".join(strip_inline_markdown(text).split()))


_DIACRITICS_RE = re.compile("[\u0610-\u061a\u064b-\u065f\u0670\u0640\u06d6-\u06ed]")
_DIGITS = str.maketrans("\u0660\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668\u0669"
                        "\u06f0\u06f1\u06f2\u06f3\u06f4\u06f5\u06f6\u06f7\u06f8\u06f9", "01234567890123456789")
_NON_WORD_RE = re.compile(r"[\W_]+")


def _fold(text: str) -> str:
    """
    Matching form of a text: markdown syntax, Arabic diacritics / tatweel, punctuation (Latin and Arabic,
    quotes included), list markers and case dropped; Arabic-Indic digits written as Latin; whitespace collapsed.
    Used only to COMPARE texts, never to write them.
    """
    text = _DIACRITICS_RE.sub("", strip_inline_markdown(text)).translate(_DIGITS)
    return _NON_WORD_RE.sub(" ", text.casefold()).strip()


def _contains(haystack: str, needle: str) -> bool:
    """Whole-word containment of one folded text in another."""
    return f" {needle} " in f" {haystack} "


_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.\u061f?!\u061b;])\s+|\n+")
_CLAUSE_SPLIT_RE = re.compile(r"[.\u061f?!\u060c,\u061b;:]+(?=\s|$)|\n+")


# "Revenue: 90,000 SAR": a label, a colon and a figure of a few words.
LABELLED_FIGURE_RE = re.compile(r"(?P<label>[^:\uff1a]{1,60})[:\uff1a]\s*(?P<value>(?=\D{0,12}\d)[^\s:]+(?:\s[^\s:]+){0,3})")


def _sentences(text: str) -> list[str]:
    out: list[str] = []
    for sentence in (p.strip() for p in _SENTENCE_SPLIT_RE.split(text)):
        # Reason: "Revenue: 90,000 SAR, clubs: 38" says one thing per part, like two lines.
        parts = re.split(r"(?<=[,\u060c])\s+", sentence) if sentence.count(":") > 1 else [sentence]
        out += parts if all(LABELLED_FIGURE_RE.fullmatch(p) for p in parts) else [sentence]
    return [s for s in out if _fold(s)]


def _record_texts(component: A2UIComponent) -> list[str]:
    """The source lines a block shows split over its fields ("January" | "test with five cafes."), each joined back into one text."""
    p = component.props
    if component.type == "proConItem":
        return [" ".join([p["title"], *p["items"]])]
    if component.type == "timelineEvent":
        return [" ".join([p["date"], p["title"], p["description"]])]
    if component.type == "comparisonTable":
        return [" ".join(row) for row in p["rows"]]
    if component.type == "quoteCard":
        speaker = " ".join([p["author"], p.get("context") or ""])
        return [f"{p['quote']} {speaker}", f"{speaker} {p['quote']}"]
    return []


def _coverage_leaves(components: list[A2UIComponent]) -> list[str]:
    leaves: list[str] = []

    def walk(value: Any) -> None:
        if isinstance(value, str):
            if key := _fold(value):
                leaves.append(key)
                # Reason: a multi-line text (two labels merged into one title) also carries each line on its own.
                if "\n" in value.strip():
                    leaves.extend(k for line in value.split("\n") if (k := _fold(line)))
        elif isinstance(value, dict):
            for k, v in value.items():
                if k not in _NON_TEXT_KEYS:
                    walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)

    for component in components:
        walk(component.props)
        records = _record_texts(component)
        if component.type in _POSITIONAL_TYPES:
            # Reason: rows typed as text ("Basic | 99" lines) are on the page as the rows of the table.
            records = [" ".join(map(str, row)) for row in [component.props["headers"], *component.props["rows"]]]
        if component.type == "statCard":
            # Reason: "Revenue: 90,000 SAR" is on the page as the card's label and its figure, in either order.
            label, value = str(component.props.get("title") or ""), str(component.props.get("value") or "")
            records = [f"{label} {value}", f"{value} {label}"]
        leaves.extend(k for text in records if (k := _fold(text)))
    return leaves


def _missing_sentences(line: str, leaves: list[str]) -> list[str]:
    """Sentences of a source line that no component leaf carries (matching ignores diacritics / punctuation)."""
    return [s for s in _sentences(line) if not any(_contains(leaf, _fold(s)) for leaf in leaves)]


def _line_covered(line: str, leaves: list[str]) -> bool:
    """A sentence-sized line is covered when each of its sentences is inside some leaf; a label / value is a leaf or opens one."""
    key = _fold(line)
    if not key:
        return True
    if len(key.split()) >= MIN_SUBSTRING_WORDS:
        return not _missing_sentences(line, leaves)
    return any(leaf == key or leaf.startswith(key + " ") for leaf in leaves)


def _label_like(line: str) -> bool:
    return len(_fold(line).split()) < MIN_SUBSTRING_WORDS


def _uncovered_text(lines: list[str], leaves: list[str]) -> list[str]:
    """The text of an item that no component carries, one entry per run of neighbouring lines; a line with a missing sentence is given whole."""
    if len(lines) > 1 and any(_contains(leaf, _fold(" ".join(lines))) for leaf in leaves):
        return []  # a hard-wrapped paragraph kept whole
    missing_lines = [ln for ln in lines if not _line_covered(ln, leaves)]
    # Reason: a lone missing label would be appended detached from its paragraph; keep them together. A line with a digit is no label.
    if missing_lines and len(missing_lines) < len(lines) and all(_label_like(ln) and not re.search(r"\d", ln) for ln in missing_lines):
        return [" ".join(lines)]
    # Reason: lines around a covered part (a table typed in the middle of a paragraph) are not neighbours: joined, they would lose their place.
    runs = groupby(lines, key=lambda ln: _line_covered(ln, leaves))
    return [" ".join(run) for covered, run in runs if not covered]


_EVIDENCE_RE = re.compile(
    r"\d|%|https?://|[$\u20ac\u00a3\u00a5\ufdfc]|\b(?:SAR|USD|EUR|AED)\b|\u0631\.\u0633|\u0631\u064a\u0627\u0644"
)
# A capitalised Latin word that is not the first word of the text: brand / competitor / source name.
_NAMED_RE = re.compile(r"(?<=\s)[A-Z][A-Za-z0-9&.-]{2,}")


# Arabic text: a quoted name, or the word after an organisation noun (شركة أرامكو, منصة سلة, مؤسسة ...).
_QUOTED_NAME_RE = re.compile(r"[\u00ab\u201c\"][^\u00bb\u201d\"\n]{2,60}[\u00bb\u201d\"]")
_ORG_NOUNS = "شركة|منصة|مؤسسة|منظمة|هيئة|وزارة|بنك|مجموعة|جامعة|تطبيق"
_NOT_A_NAME = "في|من|على|إلى|التي|الذي|تعمل|تقدم|ذات|عامة|كبيرة|ناشئة|جديدة|ما|هي|هو|أو|و"
_ORG_NAME_RE = re.compile(rf"(?<!\w)(?:{_ORG_NOUNS})\s+(?!(?:{_NOT_A_NAME})(?!\w))[\u0621-\u064aA-Za-z0-9]{{2,}}")
_ARABIC_RE = re.compile(r"[\u0600-\u06ff]")
# A Latin brand inside Arabic text: any Latin word of 3+ letters with a capital (WhatsApp, iPhone, Careem).
# Reason: match whole tokens then test case in Python — a lookahead here was quadratic on hyphen/dot runs.
_LATIN_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9&.-]{2,}")


def has_evidence(text: str) -> bool:
    """True when the text carries a number, currency, date, URL or named entity worth keeping verbatim."""
    if _EVIDENCE_RE.search(text) or _NAMED_RE.search(text) or _QUOTED_NAME_RE.search(text) or _ORG_NAME_RE.search(text):
        return True
    if not _ARABIC_RE.search(text):
        return False
    return any(any(c.isupper() for c in m.group(0)) for m in _LATIN_TOKEN_RE.finditer(text))


def _source_item_lines(body: str) -> list[tuple[str, list[str]]]:
    """Return [("bullet"|"paragraph"|"row", [source lines])] for every list item / prose block."""
    items: list[tuple[str, list[str]]] = []
    para: list[str] = []

    def flush() -> None:
        if para:
            items.append(("paragraph", para.copy()))
            para.clear()

    for line in body.splitlines():
        stripped = line.strip()
        bullet = re.match(r"^(?:[-*+]|\d+[.)])\s+(.*)$", stripped)
        if bullet:
            flush()
            items.append(("bullet", [bullet.group(1).strip()]))
        elif not stripped:
            flush()
        elif stripped.startswith("|"):
            flush()
            if not re.fullmatch(r"[|\s:-]+", stripped):  # table row kept; separator row dropped
                items.append(("row", [stripped]))
        elif stripped.startswith("```"):
            flush()
        elif stripped.startswith("#"):
            flush()
            items.append(("paragraph", [stripped.lstrip("#").strip()]))
        else:
            para.append(stripped)
    flush()
    return [(kind, lines) for kind, lines in items if any(lines)]


def extract_source_items(body: str) -> list[tuple[str, str]]:
    """Return [("bullet"|"paragraph"|"row", text)] for every list item / prose block."""
    return [(kind, " ".join(lines).strip()) for kind, lines in _source_item_lines(body)]


_LEADING_MARKER_RE = re.compile(r"^([ \t]*)(#{1,6}[ \t]+|[-*+][ \t]+|>[ \t]+)(?=\S)")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*", re.DOTALL)
_UNDERSCORE_RE = re.compile(r"(?<!\w)__(.+?)__(?!\w)", re.DOTALL)
_ITALIC_RE = re.compile(r"(?<![*\w])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![*\w])")
_CODE_SPAN_RE = re.compile(r"`([^`\n]+)`")
_URL_RE = re.compile(r"(?:https?://|www\.)[^\s*`]+", re.IGNORECASE)
# A marker is followed by a number / sign / currency: it is a comparison or value ("> 10", "+ 5%", "- 3"), not markup.
_VALUE_START_RE = re.compile(r"[\d\u0660-\u0669\u06f0-\u06f9$\u20ac\u00a3\u00a5+\-~<>=]")
# Props that hold machine values, never display text: left untouched.
_RAW_PROP_KEYS = frozenset({
    "url", "imageUrl", "code", "language", "spec", "videoUrl", "thumbnailUrl", "videoId", "href", "src",
})
# Props whose value is a short figure: leading symbols are part of the value, never list/quote markup.
_VALUE_PROP_KEYS = frozenset({"value", "change", "unit"})


def _strip_leading_markers(text: str) -> str:
    """Remove a list/heading/quote marker from each multi-word prose line; keep value-like lines whole."""
    def one(line: str) -> str:
        m = _LEADING_MARKER_RE.match(line)
        if not m:
            return line
        rest = line[m.end():]
        words = rest.split()
        single_hash = m.group(2).strip() == "#"
        if _VALUE_START_RE.match(rest) or len(words) < 2 or (single_hash and len(words) < 3):
            return line
        return m.group(1) + rest

    return "\n".join(one(line) for line in text.split("\n"))


def strip_inline_markdown(text: str, *, markers: bool = True) -> str:
    """
    Drop markdown syntax (line-start `#`/`-`/`>` markers on multi-word prose lines, **bold**, __bold__,
    *italic*, `code`) and keep every word. The blocks have no inline-formatting slot, so a literal marker
    would render as text. Leading symbols before a number, short values and URLs are never touched.
    """
    urls: list[str] = []

    def hide(match: re.Match[str]) -> str:
        urls.append(match.group(0))
        return f"\x00{len(urls) - 1}\x00"

    text = _URL_RE.sub(hide, text)
    if markers:
        text = _strip_leading_markers(text)
    for pattern in (_BOLD_RE, _UNDERSCORE_RE, _ITALIC_RE, _CODE_SPAN_RE):
        text = pattern.sub(r"\1", text)
    text = text.strip()
    return re.sub(r"\x00(\d+)\x00", lambda m: urls[int(m.group(1))], text)


def _plain(text: str) -> str:
    return strip_inline_markdown(text)


# Fields that hold a heading / label (never prose): a trailing colon is list-marker punctuation there.
_LABEL_KEYS: dict[str, frozenset[str]] = {
    "heading": frozenset({"text"}),
    "headlineCard": frozenset({"title"}),
    "calloutCard": frozenset({"title"}),
    "stepCard": frozenset({"title"}),
    "keyTakeaways": frozenset({"title"}),
    "statCard": frozenset({"title", "label"}),
    "metricRow": frozenset({"label"}),
    "proConItem": frozenset({"title"}),
    "timelineEvent": frozenset({"date"}),
    "quoteCard": frozenset({"author"}),
}


def strip_label_colon(text: str) -> str:
    """Drop a trailing ':' / full-width colon from a heading or label."""
    return _TRAILING_COLON_RE.sub("", text)


def clean_component(component: A2UIComponent) -> A2UIComponent:
    """Strip inline markdown from every display-text leaf of a component (code and URLs untouched)."""
    if component.type in ("codeBlock", "figureBlock"):
        return component

    label_keys = _LABEL_KEYS.get(component.type, frozenset())

    def walk(value: Any, markers: bool = True) -> Any:
        if isinstance(value, str):
            return strip_inline_markdown(value, markers=markers)
        if isinstance(value, dict):
            return {
                k: (
                    v if k in _RAW_PROP_KEYS
                    else strip_label_colon(walk(v, markers and k not in _VALUE_PROP_KEYS)) if k in label_keys and isinstance(v, str)
                    else walk(v, markers and k not in _VALUE_PROP_KEYS)
                )
                for k, v in value.items()
            }
        if isinstance(value, list):
            return [walk(v, markers) for v in value]
        return value

    component.props = walk(component.props)
    return component


# Prose components and the props that carry their text. Only these are ever dropped as repeats/blank.
_PROSE_FIELDS: dict[str, tuple[str, ...]] = {
    "tldr": ("content",),
    "headlineCard": ("title", "summary"),
    "calloutCard": ("title", "content"),
    "keyTakeaways": ("title", "items"),
    "bulletList": ("text", "items"),
    "quoteCard": ("quote", "text"),
}
# A repeated piece must be at least this long to count as the same prose (not a label).
MIN_REPEAT_CHARS = 12


def _norm(text: str) -> str:
    return " ".join(text.split())


# Props that never show as text (machine values, ids, enums): excluded from repeat matching.
_HIDDEN_PROP_KEYS = _RAW_PROP_KEYS | frozenset({"type", "id", "zone", "platform", "trend", "changeType", "level", "sentiment"})


def _leaf_strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for k, v in value.items() if k not in _HIDDEN_PROP_KEYS for s in _leaf_strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _leaf_strings(v)]
    return []


def _prose_pieces(component: A2UIComponent) -> list[str] | None:
    """Normalised non-empty text pieces of a prose component; None for every other type."""
    fields = _PROSE_FIELDS.get(component.type)
    if fields is None:
        return None
    return [p for f in fields for s in _leaf_strings(component.props.get(f)) if (p := _norm(s))]


def drop_empty_components(components: list[A2UIComponent]) -> list[A2UIComponent]:
    """Remove prose components whose visible text props are ALL blank (they render as an empty placeholder)."""
    return [c for c in components if _prose_pieces(c) != []]


def drop_repeated_prose(components: list[A2UIComponent], body: str = "") -> list[A2UIComponent]:
    """
    Keep each stretch of prose once. A prose component whose every text piece already appears inside
    another kept component is redundant (a paragraph split into headline + callout + takeaways, then
    gap-filled again as a whole). Longest components are kept first; the survivor moves to the position
    of the first fragment it absorbed, so the text keeps its place in the section. Nothing is reworded.
    """
    whole = set(_source_sentence_keys(body))
    pieces = [_prose_pieces(c) for c in components]
    haystack = ["\n".join(_norm(s) for s in _leaf_strings(c.props)) for c in components]
    # Reason: a label (every piece under MIN_SUBSTRING_WORDS words) is its own source line; finding its words
    # inside a longer sentence does not make the label line shown, so labels are never dropped as repeats.
    kept = {
        i for i, p in enumerate(pieces)
        if p is None or max(map(len, p), default=0) < MIN_REPEAT_CHARS or all(len(x.split()) < MIN_SUBSTRING_WORDS for x in p)
    }
    position = {i: i for i in range(len(components))}
    droppable = sorted(
        (i for i in range(len(components)) if i not in kept),
        key=lambda i: (-sum(map(len, pieces[i] or [])), i),
    )
    for i in droppable:
        owners = []
        for piece in pieces[i] or []:
            # Reason: a sentence the model cut short ends with a stop the source does not have there. A whole sentence of the
            # source keeps its stop: a longer sentence that starts with the same words does not show it.
            cut = not whole.intersection(map(_fold, _sentences(piece)[-1:]))
            text = piece.rstrip(_WORD_EDGE) if cut else piece
            pattern = re.compile(r"(?<!\w)" + re.escape(text) + r"(?!\w)")
            owner = next((k for k in sorted(kept) if pattern.search(haystack[k])), None)
            if owner is None:
                break
            owners.append(owner)
        else:
            for owner in owners:
                if pieces[owner] is not None:  # only prose survivors may move
                    position[owner] = min(position[owner], i)
            continue
        kept.add(i)
    return [components[i] for i in sorted(kept, key=lambda i: (position[i], i))]


def drop_duplicate_components(components: list[A2UIComponent]) -> list[A2UIComponent]:
    """
    Keep the first of any prose or step cards whose WHOLE visible text is identical (a verdict headline followed
    by a callout holding only that verdict). The text stays once, so nothing is lost. Other cards are never merged:
    two figures or links can share every visible word and differ in value or URL. Headings are never dropped.
    """
    seen: set[str] = set()
    kept: list[A2UIComponent] = []
    for component in components:
        text = _key(" ".join(s for s in _leaf_strings(component.props) if s.strip()))
        if text and text in seen and component.type in _TRACE_FIELDS:
            continue
        seen.add(text)
        kept.append(component)
    return kept


# Fields whose long text must be a verbatim slice of the source (prose + step descriptions).
_TRACE_FIELDS: dict[str, tuple[str, ...]] = {**_PROSE_FIELDS, "stepCard": ("title", "description")}


def _source_haystack(body: str) -> str:
    """Source in matching form (see `_fold`): markdown, diacritics and punctuation gone, hard wraps joined."""
    return _fold(body)


def _traceable_piece(piece: str, haystack: str) -> bool:
    """Short pieces (labels) are not checked; a sentence-sized piece is traceable when every clause is in the source."""
    if len(_fold(piece).split()) < MIN_SUBSTRING_WORDS:
        return True
    return all(_contains(haystack, f) for clause in _CLAUSE_SPLIT_RE.split(piece) if (f := _fold(clause)))


def drop_untraceable_components(components: list[A2UIComponent], body: str) -> list[A2UIComponent]:
    """
    /generate copies the source verbatim. A prose component is a paraphrase when a clause of a sentence-sized
    piece (>= 4 words) occurs nowhere in the section source, compared after normalising diacritics, punctuation,
    quotes, list markers, whitespace and digit scripts. Splitting, re-joining or re-punctuating source text is
    NOT a paraphrase. A paraphrase is dropped; gap-fill then restores the source text.
    """
    haystack = _source_haystack(body)
    kept: list[A2UIComponent] = []
    for component in components:
        fields = _TRACE_FIELDS.get(component.type)
        pieces = [] if fields is None else [s for f in fields for s in _leaf_strings(component.props.get(f))]
        if component.type == "stepCard":
            # Reason: a "Step 1:" the model adds is taken off later; it does not make the step a paraphrase.
            pieces = [_STEP_LABEL_RE.sub("", piece) for piece in pieces]
        if all(_traceable_piece(piece, haystack) for piece in pieces):
            kept.append(component)
    return kept


MAX_HEADER_WORDS = 3
_TABLE_ROW_RE = re.compile(r"^[ \t]*\|.*$", re.M)
# Punctuation around a word that a field may drop or add. Signs, currency, digits and diacritics are part of the word.
_WORD_EDGE = ".,:;!?\u060c\u061b\u061f\"\u201c\u201d\u00ab\u00bb()"


def _exact_words(text: str) -> list[str]:
    return [w for token in _plain(text).split() if (w := token.strip(_WORD_EDGE)) and w not in "-\u2013\u2014|"]


# A longer list of labelled figures reads better as the list it is.
NUMBER_CARDS_MAX_RUN = 6
# The most cards the code adds to one section; further lines stay in their list.
NUMBER_CARDS_MAX_ADDED = 50


# "Date: 14 May", "Floor: 3", "Order number: 123": where, when and which one, not an amount.
_NOT_AMOUNT_RE = re.compile(
    r"^(?:date|time|room|floor|building|street|page|version|zip|ext|(?:order|room|id) (?:no|number))\b"
    r"|\d\s?(?:am|pm|jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)$"
    r"|^(?:التاريخ|الموعد|الساعة|الدور|الطابق|الشارع|المبنى|الغرفة|رقم)\b"
    r"|\d\s?(?:يناير|فبراير|مارس|أبريل|مايو|يونيو|يوليو|أغسطس|سبتمبر|أكتوبر|نوفمبر|ديسمبر|صباحا|مساء)$", re.I,
)


def _is_metric(value: str) -> bool:
    """A figure worth a card of its own, with one word at most after it ("90,000 SAR"): not a year, a code, a phone number or an address."""
    figures = read_figures(value)
    if len(figures) != 1 or value[:figures[0].start].strip() or len(value[figures[0].end:].split()) > 1:
        return False
    # Reason: a bare "2019", "11564" or "050..." is a year, a code or a phone number; "90,000", "38" and "1500 SAR" are amounts.
    return not re.fullmatch(r"\+?(?:0\d+|\d{4,})[.]?", value.strip())


def add_number_cards(components: list[A2UIComponent], body: str) -> list[A2UIComponent]:
    """
    Every line of the note that is a label and a figure ("Active clubs: 38") gets its number card, also when the model put it in a
    list or left it out: the choice of the card does not depend on the run. A line a table, a step or another block already
    shows stays there, and so does a list of more than NUMBER_CARDS_MAX_RUN such lines.
    """
    sentences = [_plain(s) for s in _source_sentences(_TABLE_ROW_RE.sub("", body))]
    lines = [s.rstrip(" .,\u060c") for s in sentences]
    matches = [
        m if (m := LABELLED_FIGURE_RE.fullmatch(line)) and _is_metric(m["value"]) and not _STEP_LABEL_RE.match(line)
        and not _NOT_AMOUNT_RE.search(_DIACRITICS_RE.sub("", line)) else None for line in lines
    ]
    shown = [_fold(" ".join(_leaf_strings(c.props))) for c in components if c.type not in _PROSE_FIELDS and c.type != "statCard"]
    cards = [_fold(" ".join(_leaf_strings(c.props))) for c in components if c.type == "statCard"]
    out = list(components)
    for is_line, run in groupby(matches, key=bool):
        lines = list(run)
        if not is_line or len(lines) > NUMBER_CARDS_MAX_RUN:
            continue
        for m in lines[:NUMBER_CARDS_MAX_ADDED + len(components) - len(out)]:
            label, value = m["label"].strip(), m["value"].strip()
            line = (_fold(f"{label} {value}"), _fold(f"{value} {label}"))
            if any(_contains(text, words) for text in shown for words in line):
                continue
            # Reason: one card is one copy of the line; a line the note has twice gets a second card.
            card = next((text for text in cards if any(_contains(text, words) for words in line)), None)
            if card is not None:
                cards.remove(card)
                continue
            out.append(A2UIComponent(type="statCard", id=f"number-{len(out)}", props={"title": label, "value": value, "changeType": "neutral", "highlight": False}, zone="metrics"))
    return out


def true_number_cards(components: list[A2UIComponent], body: str) -> list[A2UIComponent]:
    """
    A number card shows a figure of the note, written as the note writes it, under the note's own words: the label next to the
    figure ("Revenue: 90,000 SAR"), or the whole sentence that has it. A label in other words is replaced by that sentence. The
    card goes only when the note does not have the figure, or another number card already shows the sentence.
    """
    if not any(c.type == "statCard" for c in components):
        return components
    headings = {_fold(m.group(2)) for m in _MD_HEADING_RE.finditer(body)}
    sentences = [_plain(s) for s in _source_sentences(_TABLE_ROW_RE.sub("", body))]
    keys = [_fold(s) for s in sentences]
    figures = [read_figures(s) for s in sentences]
    having: dict[str, list[int]] = {}
    for n, listed in enumerate(figures):
        for number in {f.number for f in listed}:
            having.setdefault(number, []).append(n)
    used: set[int] = set()
    out: list[A2UIComponent] = []
    for component in components:
        if component.type != "statCard":
            out.append(component)
            continue
        p = component.props
        label, value, unit = (str(p.get(k) or "").strip() for k in ("title", "value", "unit"))
        if unit and _fold(unit) not in _fold(value).split() and unit not in value:
            value = f"{value} {unit}" if unit != "%" else f"{value}%"
        words = set(_fold(label).split())
        wanted = read_figures(value)
        places = having.get(wanted[0].number, []) if len(wanted) == 1 else range(len(sentences))
        found = [(n, *hit) for n in places if n not in used and (hit := find_figure(sentences[n], value, figures[n]))]
        # Reason: two sentences can have the same number: first the one that writes it as the card does, then the one the label is about.
        found.sort(key=lambda hit: (not hit[2], -len(words & set(keys[hit[0]].split()))))
        for n, figure, _ in found:
            title, lines = _number_label(label, figure, n, sentences, keys, headings, used)
            if not title:
                continue
            used.update(lines)
            # Reason: a change or a trend is the model's reading; the sentence says it.
            component.props = {**{k: v for k, v in p.items() if k not in ("unit", "change")}, "title": title, "value": figure, "changeType": "neutral"}
            out.append(component)
            break
    return out


def _number_label(label: str, figure: str, n: int, sentences: list[str], keys: list[str], headings: set[str], used: set[int]) -> tuple[str, list[int]]:
    """The note's words for the figure in sentence `n`, and the source sentences the card then shows; no words when it has none."""
    if keys[n] != _fold(figure):
        name = sentences[n].rstrip(" .,\u060c\u061b;").removesuffix(figure).rstrip()
        if name.endswith((":", "\uff1a")):  # "Revenue: 90,000 SAR" under a big "90,000 SAR" says the figure twice
            return name[:-1].rstrip(), [n]
        if keys[n] in (_fold(f"{label} {figure}"), _fold(f"{figure} {label}")):
            return label, [n]
        return ("", []) if keys[n] in headings else (sentences[n], [n])  # a heading is shown on its own
    if n and keys[n - 1] in headings:  # the heading component shows the name; the card then drops its copy of it
        return sentences[n - 1], [n]
    # Reason: a figure alone on its line is named by the short line next to it that the model's label is about.
    near = [
        m for m in (n - 1, n + 1)
        if 0 <= m < len(keys) and m not in used and not re.search(r"\d", keys[m]) and keys[m] not in headings
        and (_fold(label) == keys[m] or (_label_like(sentences[m]) and set(_fold(label).split()) & set(keys[m].split())))
    ]
    return (strip_label_colon(sentences[near[0]]), [near[0], n]) if len(near) == 1 else ("", [])


def cut_lines_on_number_cards(components: list[A2UIComponent], body: str) -> list[A2UIComponent]:
    """
    Take out of the other cards the sentences and list items that a number card shows; a card left with no text goes. A line the
    note has more than once stays as often as the note has it: the first copies go.
    """
    shown: Counter[str] = Counter()
    for c in components:
        if c.type == "statCard":
            label, value = _fold(str(c.props.get("title") or "")), _fold(str(c.props.get("value") or ""))
            # Reason: a short label ("Revenue") alone is not the line; the label with its figure is.
            shown.update([label] if _contains(label, value) else {f"{label} {value}", f"{value} {label}"})
    if not shown:
        return components
    others = Counter(
        _fold(s) for c in components if c.type != "quoteCard" for f in _PROSE_FIELDS.get(c.type, ())
        for text in _leaf_strings(c.props.get(f)) for s in _sentences(text)
    )
    keys = _source_sentence_keys(body)
    surplus = {line: others[line] - max(0, keys.count(line) - cards) for line, cards in shown.items()}

    def is_copy(sentence: str) -> bool:
        line = _fold(sentence)
        if surplus.get(line, 0) <= 0:
            return False
        surplus[line] -= 1
        return True

    def cut(value: Any) -> Any:
        if isinstance(value, str):
            sentences = _sentences(value)
            left = [s for s in sentences if not is_copy(s)]
            return value if len(left) == len(sentences) else ("\n" if "\n" in value else " ").join(left)
        if isinstance(value, dict):
            return {**value, "text": cut(value["text"])} if isinstance(value.get("text"), str) else value
        return [new for item in value if (new := cut(item)) == item or any(map(_fold, _leaf_strings(new)))] if isinstance(value, list) else value

    out: list[A2UIComponent] = []
    for c in components:
        if fields := [f for f in _PROSE_FIELDS.get(c.type, ()) if c.type != "quoteCard" and c.props.get(f)]:
            before = {f: c.props[f] for f in fields}
            after = {f: cut(v) for f, v in before.items()}
            if after != before:
                body = [f for f in fields if f != "title"] or fields
                # Reason: a title above nothing says nothing; gap-fill restores one the source has.
                if not any(map(_fold, _leaf_strings({f: after[f] for f in body}))):
                    continue
                c.props.update(after)
        out.append(c)
    return out


def drop_broken_records(components: list[A2UIComponent], body: str) -> list[A2UIComponent]:
    """
    A block that splits a line over its fields (pros and cons, timeline event, comparison table, quote) stays only when its
    records are runs of WHOLE source sentences, word for word and in source order. Otherwise the block goes, and gap-fill shows
    the text. Table headers are the one thing the source may not have: a label of up to MAX_HEADER_WORDS words without a digit.
    A number card keeps the note's figure and words (see true_number_cards). A card that only repeats a kept record goes too. `body` includes the headings, since a sub-heading can be a card's title.
    """
    components = cut_lines_on_number_cards(true_number_cards(components, body), body)
    if not any(map(_record_texts, components)):
        return components
    words: list[str] = []
    edges = [0]
    for sentence in _source_sentences(_TABLE_ROW_RE.sub("", body)):
        words += _exact_words(sentence)
        edges.append(len(words))
    ends = set(edges)
    folded = _fold(body)
    headings = {_fold(m.group(2)) for m in _MD_HEADING_RE.finditer(body)}

    def whole(texts: list[str]) -> bool:
        after = 0
        for needle in map(_exact_words, texts):
            at = next((e for e in edges if e >= after and words[e:e + len(needle)] == needle and e + len(needle) in ends), None)
            if not needle or at is None:
                return False
            after = at + len(needle)
        return True

    table = [[_exact_words(cell) for cell in _split_cells(line)] for line in _TABLE_ROW_RE.findall(body) if not re.fullmatch(r"[|\s:-]+", line)]

    def is_source_table(p: dict) -> bool:
        own = [[_exact_words(cell) for cell in row] for row in [p["headers"], *p["rows"]]]
        return any(table[n:n + len(own)] == own for n in range(len(table)))

    def is_header(text: str) -> bool:
        return bool(text) and (_contains(folded, _fold(text)) or (len(text.split()) <= MAX_HEADER_WORDS and not re.search(r"\d", text)))

    def keep(component: A2UIComponent) -> bool:
        p = component.props
        if component.type == "proConItem" and not whole(_record_texts(component)):
            # Reason: the items can be whole under a title of the model's own; see name_cards.
            p["title"] = ""
        if component.type == "quoteCard":
            return any(whole([text]) for text in _record_texts(component))
        if component.type == "comparisonTable":
            if is_source_table(p):
                return True
            # Reason: a sub-heading is shown on its own, so a cell that holds one would repeat it.
            if any(_fold(cell) in headings for row in p["rows"] for cell in row):
                return False
            if not all(map(is_header, p["headers"])) or any(len(row) != len(p["headers"]) or len(row) < 2 for row in p["rows"]):
                return False
        return whole(_record_texts(component))

    source = f" {' '.join(words)} "
    kept: list[A2UIComponent] = []
    seen: list[list[str]] = []
    for component in components:
        if _record_texts(component):
            if not keep(component):
                continue
            records = [f" {' '.join(_exact_words(text))} " for text in _record_texts(component)]
            # Reason: a note can hold the same lines twice; only a copy more than the note has is a repeat.
            if seen.count(records) >= min((n for record in records if (n := source.count(record))), default=1):
                continue
            seen.append(records)
        kept.append(component)
    shown = [_fold(text) for component in kept for text in _record_texts(component)]
    # Reason: a short text is shown when it is a field of its own; the name in a table row or a date is not the list that names it.
    fields = {
        _fold(text) for component in kept if component.type != "comparisonTable" and _record_texts(component)
        for text in _leaf_strings({k: v for k, v in component.props.items() if k != "date"})
    }

    def repeats(component: A2UIComponent) -> bool:
        if _record_texts(component) or component.type not in (*_PROSE_FIELDS, "statCard"):
            return False
        texts = [t for f in (*_PROSE_FIELDS.get(component.type, ()), "title") for t in _leaf_strings(component.props.get(f)) if _fold(t)]
        # Reason: a short title above a repeated sentence is no reason to keep the card; gap-fill restores one the source has.
        if long := [t for t in texts if not _label_like(t)]:
            return not any(_missing_sentences(t, shown) for t in long)
        return bool(texts) and all(_fold(t) in fields for t in texts)

    return [c for c in kept if not repeats(c)]


# The field of a card that a sub-heading right above it names.
_NAMED_BY_HEADING = {"proConItem": "title", "timelineEvent": "date"}


def name_cards(components: list[A2UIComponent]) -> list[A2UIComponent]:
    """
    A sub-heading ("### Pros") right above a card that has no name of its own becomes that card's name, so it is not shown twice.
    A heading above both sides of a pros and cons list names neither. A side left without a name gets the plain English word; in
    Arabic the app names it.
    """
    out: list[A2UIComponent] = []
    for component, below in zip(components, [*components[1:], None]):
        field = _NAMED_BY_HEADING.get(component.type)
        above = out[-1] if out else None
        if field and not component.props[field]:
            both_sides = component.type == "proConItem" and below is not None and below.type == "proConItem" and not below.props["title"]
            if above and above.type == "heading" and above.props["level"] > 2 and not both_sides:
                component.props = {**component.props, field: above.props["text"]}
                out.pop()
            elif component.type == "proConItem" and not _ARABIC_RE.search(" ".join(component.props["items"])):
                component.props = {**component.props, "title": "Pros" if component.props["variant"] == "pro" else "Cons"}
        out.append(component)
    return out


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text)


def _has_words(hay: list[str], needle: list[str]) -> bool:
    """Whole-word, contiguous containment of one word sequence in another."""
    n = len(needle)
    return n > 0 and any(hay[i:i + n] == needle for i in range(len(hay) - n + 1))


def _step_words(component: A2UIComponent) -> list[str]:
    return _words(" ".join(_leaf_strings([component.props.get("title"), component.props.get("description")])))


def _list_items(component: A2UIComponent) -> list[str]:
    """Item texts of a list card (a model bulletList holds one `text`, a gap-fill list and keyTakeaways hold `items`)."""
    items = component.props.get("items", [component.props.get("text")])
    return [text for i in items if isinstance(text := i.get("text") if isinstance(i, dict) else i, str)]


def _with_and_without_label(text: str) -> tuple[str, str]:
    label = _STEP_LABEL_RE.match(_plain(text))
    return _fold(text), _fold(_plain(text)[label.end():] if label else text)


def _shown_by(text: str, line: str) -> bool:
    """`line` is the whole of `text`, or `text` after a step label. A label on `text` alone is not shown."""
    folded = _fold(text)
    return bool(folded) and folded in _with_and_without_label(line)


def _card_text(card: A2UIComponent) -> tuple[str, list[str]]:
    """(title and description as one text, the title and each description line) of a stepCard."""
    title, description = (str(card.props.get(k, "")) for k in ("title", "description"))
    return f"{title} {description}", [line for line in (title, *description.split("\n")) if _fold(line)]


def _list_shows_card(items: list[str], card: A2UIComponent, adjacent: bool) -> bool:
    whole, lines = _card_text(card)
    if any(_shown_by(whole, i) for i in items) or (lines and all(any(_shown_by(line, i) for i in items) for line in lines)):
        return True
    # Reason: an item next to the run can hold the whole card and more ("title: description. And ...").
    return adjacent and any(_has_words(_words(i), _step_words(card)) for i in items)


def drop_steps_echoed_by_lists(components: list[A2UIComponent]) -> list[A2UIComponent]:
    """
    A list card (keyTakeaways, or a stretch of bulletLists) and a run of stepCards showing the same lines show them twice.
    (a) the step cards of all runs together show every list item: the list goes. (b) else each run whose every card the list
    shows goes. (c) then the items the remaining cards show leave the list. An item leaves only when it is a card's whole text,
    title or description line, or that text without the step label (`_shown_by`): what is removed is wholly in what stays.
    Nothing is reworded or moved.
    """
    runs: list[list[int]] = []
    lists: list[list[int]] = []
    for i, c in enumerate(components):
        groups = runs if c.type == "stepCard" else lists if c.type in ("bulletList", "keyTakeaways") else None
        if groups is None:
            continue
        if groups and groups[-1][-1] == i - 1 and c.type != "keyTakeaways" and components[i - 1].type == c.type:
            groups[-1].append(i)
        else:
            groups.append([i])
    dropped: set[int] = set()

    def shown(text: str) -> bool:
        cards = [_card_text(components[k]) for run in runs for k in run if k not in dropped]
        return any(_shown_by(text, line) for whole, lines in cards for line in (whole, *lines))

    for group in lists:
        texts = [text for i in group for text in _list_items(components[i])]
        if not all(map(shown, texts)):
            for run in runs:
                adjacent = run[-1] + 1 == group[0] or group[-1] + 1 == run[0]
                if all(_list_shows_card(texts, components[k], adjacent) for k in run):
                    dropped.update(run)
        for i in group:
            items = _list_items(components[i])
            kept = [text for text in items if not shown(text)]
            if items and not kept:
                dropped.add(i)
            elif len(kept) < len(items):
                props = components[i].props
                components[i].props = {**props, "items": [
                    e for e in props["items"] if (e.get("text") if isinstance(e, dict) else e) in kept
                ]}
    return [c for i, c in enumerate(components) if i not in dropped]


def _label_and_body(component: A2UIComponent, source_keys: list[str]) -> tuple[str, str] | None:
    """
    (label, first body line) of a component that labels a body: a title-only headlineCard (body = the
    source line that follows the label) or a calloutCard holding a title and its own content.
    """
    props = component.props
    if component.type == "headlineCard" and isinstance(props.get("title"), str):
        label = _key(props["title"])
        if label and not any(_key(s) for s in _leaf_strings(props.get("summary"))) and label in source_keys:
            at = source_keys.index(label)
            if at + 1 < len(source_keys):
                return label, source_keys[at + 1]
    if component.type == "calloutCard" and isinstance(props.get("title"), str) and isinstance(props.get("content"), str):
        label, content = _key(props["title"]), _key(props["content"])
        if label and content:
            return label, content
    return None


def place_labels_before_bodies(components: list[A2UIComponent], body: str) -> list[A2UIComponent]:
    """
    A label card must come before the body it labels. `drop_repeated_prose` moves a whole-section
    survivor up to its first absorbed fragment, which can leave the label card behind it. When the label's
    body is shown by an EARLIER component: inside a bulletList the label becomes the list item right before
    that body (the card is removed, its text stays once); otherwise the card moves in front of that component.
    Order of everything else and every word are untouched.
    """
    source_keys = [k for line in body.splitlines() if (k := _key(line))]
    out = list(components)
    i = 0
    while i < len(out):
        pair = _label_and_body(out[i], source_keys)
        i += 1
        if pair is None:
            continue
        label, first_line = pair
        k = next((j for j in range(i - 1) if first_line in "\n".join(_key(s) for s in _leaf_strings(out[j].props))), None)
        if k is None:
            continue
        card, owner = out[i - 1], out[k]
        items = owner.props.get("items") if owner.type == "bulletList" else None
        if isinstance(items, list) and all(isinstance(it, dict) and isinstance(it.get("text"), str) for it in items):
            at = next((n for n, it in enumerate(items) if first_line in _key(it["text"])), None)
            if at is not None:
                if at == 0 or _key(items[at - 1]["text"]) != label:
                    owner.props = {**owner.props, "items": [*items[:at], {"text": label}, *items[at:]]}
                del out[i - 1]
                i -= 1
                continue
        del out[i - 1]
        out.insert(k, card)
    return out


def dedupe_repeated_titles(components: list[A2UIComponent], body: str) -> list[A2UIComponent]:
    """
    One source paragraph split over several cards repeats the same title on each. Consecutive cards with the
    same title (normalised) whose other text comes from the same source item keep the title on the first card
    only; the title text stays once and no body text changes. Anything not traceable to one item is left alone.
    """
    items = [_fold(" ".join(lines)) for _, lines in _source_item_lines(body)]

    def item_of(component: A2UIComponent) -> int | None:
        rest = _fold(" ".join(_leaf_strings({k: v for k, v in component.props.items() if k != "title"})))
        return next((i for i, t in enumerate(items) if rest and rest in t), None)

    first: A2UIComponent | None = None  # the card that carries the title of the current repeat run
    for component in components:
        # Reason: these cards need their title: two events can hold the same words, an untitled side gets a name of its own, and a
        # number without its label says nothing.
        title = None if component.type in (*_NAMED_BY_HEADING, "statCard") else component.props.get("title")
        key = _fold(title) if isinstance(title, str) else ""
        if key and first is not None and key == _fold(first.props["title"]):
            at = item_of(component)
            if at is not None and at == item_of(first):
                component.props = {**component.props, "title": ""}
                continue
        first = component if key else None
    return components


# Types the web can place inside a columnLayout (COMPOSABLE_TYPES in lib/utils/agui-block-mapping.ts).
_ROW_TYPES = frozenset({"statCard", "stepCard", "headlineCard", "profileCard", "calloutCard", "linkPreview", "keyTakeaways", "proConItem"})
ROW_MAX_CARDS = 4
ROW_MAX_CHARS = 220
# Cards up to ROW_MAX_HALF_CHARS fit a half-width column. layout.width is NOT consulted: the selector
# stamps "full" on nearly every card (run 7), so honouring it would leave rows empty. A row holding a card
# longer than ROW_MAX_CHARS keeps at most ROW_MAX_LONG_CARDS cards (each column is ~half a reading line).
ROW_MAX_HALF_CHARS = 450
ROW_MAX_LONG_CARDS = 3


def _card_chars(component: A2UIComponent) -> int:
    return len(_norm(" ".join(_leaf_strings(component.props))))


def _is_label_card(component: A2UIComponent) -> bool:
    """A title-only headlineCard labels the body after it: it heads a stretch, it is never a row member."""
    return component.type == "headlineCard" and not any(_norm(s) for s in _leaf_strings(component.props.get("summary")))


def _is_row_card(component: A2UIComponent) -> bool:
    if component.type not in _ROW_TYPES or _is_label_card(component):
        return False
    return _card_chars(component) <= ROW_MAX_HALF_CHARS


# Card families that sit well side by side; every other type pairs only with its own type.
_STAT_FAMILY = frozenset({"statCard"})
_TEXT_FAMILY = frozenset({"calloutCard", "keyTakeaways", "headlineCard"})  # stepCard is its own family: steps pair only with steps
_TITLE_KEYS = ("title", "label", "headline")
ROW_MAX_LENGTH_RATIO = 2


def _card_shape(component: A2UIComponent) -> tuple[str, bool]:
    """(family, titled): cards share a row only when both match."""
    family = "stat" if component.type in _STAT_FAMILY else "text" if component.type in _TEXT_FAMILY else component.type
    titled = any(_norm(s) for k in _TITLE_KEYS for s in _leaf_strings(component.props.get(k)))
    return family, titled


def _compatible_segments(run: list[int], components: list[A2UIComponent]) -> list[list[int]]:
    """Split a run of row cards into consecutive stretches of same-shape, similar-length cards."""
    segments: list[list[int]] = []
    shape: tuple[str, bool] | None = None
    lo = hi = 0
    for k in run:
        c_shape, chars = _card_shape(components[k]), max(_card_chars(components[k]), 1)
        if segments and c_shape == shape and max(hi, chars) <= ROW_MAX_LENGTH_RATIO * min(lo, chars):
            segments[-1].append(k)
            lo, hi = min(lo, chars), max(hi, chars)
        else:
            segments.append([k])
            shape, lo, hi = c_shape, chars, chars
    return segments


def group_short_rows(components: list[A2UIComponent], section_id: str) -> list[A2UIComponent]:
    """
    Mark runs of 2-4 consecutive compatible cards as one side-by-side row via `layout.group`.
    Compatible = same family (stat-like vs text-like), both titled or both untitled, and the longest at most
    twice the shortest. A heading, a label card, a long prose block (> ROW_MAX_HALF_CHARS) or any non-card
    component ends a run; a stretch with a mid-size card holds at most 3 per row. Longer stretches split into
    balanced rows (never a lone card). A card with no compatible neighbour stays alone. Order and content are never changed.
    """
    runs: list[list[int]] = []
    current: list[int] = []
    for i, component in enumerate(components):
        if _is_row_card(component):
            current.append(i)
            continue
        runs.append(current)
        current = []
    runs.append(current)
    row = 0
    for segment in (seg for run in runs for seg in _compatible_segments(run, components)):
        if len(segment) < 2:
            continue
        longest = max(_card_chars(components[k]) for k in segment)
        per_row = ROW_MAX_CARDS if longest <= ROW_MAX_CHARS else ROW_MAX_LONG_CARDS
        rows = -(-len(segment) // per_row)
        base, extra = divmod(len(segment), rows)
        start = 0
        for r in range(rows):
            size = base + (1 if r < extra else 0)
            row += 1
            for k in segment[start:start + size]:
                components[k].layout = {**(components[k].layout or {}), "group": f"{section_id}-row-{row}"}
            start += size
    return components


def _bullet_list(texts: list[str]) -> A2UIComponent:
    return A2UIComponent(
        type="bulletList", id="bullet-list", props={"items": [{"text": t} for t in texts]}, zone="content",
    )


_TABLE_BLOCK_RE = re.compile(r"(?:^[ \t]*\|.*\|[ \t]*\n?){3,}", re.MULTILINE)


def _split_cells(line: str) -> list[str]:
    return [c.replace("\\|", "|").strip() for c in re.split(r"(?<!\\)\|", line.strip())[1:-1]]


def _table_components(body: str, leaves: list[str]) -> tuple[str, list[A2UIComponent]]:
    """
    Pull markdown tables (header, separator, rows) out of the body. A table no component already
    covers becomes ONE dataTable (every cell kept); covered tables are just removed from the body.
    """
    tables: list[A2UIComponent] = []

    def take(match: re.Match[str]) -> str:
        lines = [ln for ln in match.group(0).splitlines() if ln.strip()]
        if not re.fullmatch(r"[|\s:-]+", lines[1].strip()):
            return match.group(0)  # not a real table: leave rows to the item path
        headers = _split_cells(lines[0])
        rows = [(_split_cells(ln) + [""] * len(headers))[: len(headers)] for ln in lines[2:]]
        if not all(_line_covered(c, leaves) for row in rows for c in row):
            tables.append(A2UIComponent(
                type="dataTable", id="data-table", props={"headers": headers, "rows": rows}, zone="content",
            ))
        return "\n"

    return _TABLE_BLOCK_RE.sub(take, body), tables


MAX_LABEL_WORDS = 5


def _standalone_label(text: str) -> str:
    """A short label-only line emitted on its own drops its trailing colon (format, not content)."""
    return strip_label_colon(text) if _TRAILING_COLON_RE.search(text) and len(text.split()) <= MAX_LABEL_WORDS else text


def coverage_components(body: str, built: list[A2UIComponent]) -> list[A2UIComponent]:
    """
    Gap-fill for source text no component carries verbatim. Markdown tables become a dataTable; items
    carrying evidence are kept verbatim in ONE bulletList; the remaining uncovered items are merged in
    full (never cut) into a second one. Coverage is exact text, never token overlap: a component holding
    two of an item's three sentences, or the body without its label, leaves the item uncovered.
    """
    leaves = _coverage_leaves(built)
    body, tables = _table_components(body, leaves)
    evidence: list[str] = []
    rest: list[str] = []
    for _, lines in _source_item_lines(body):
        for text in _uncovered_text(lines, leaves):
            (evidence if has_evidence(text) else rest).append(_standalone_label(_plain(text)))
    return [*tables, *(_bullet_list(items) for items in (evidence, rest) if items)]


MAX_SENTENCE_RUN = 6  # longest run of consecutive sentences matched as one card text


def _source_units(body: str) -> dict[str, str]:
    """folded text -> exact source text, for every run of consecutive sentences within a source item (a label line counts as one) and every whole item."""
    units: dict[str, str] = {}

    def add(text: str) -> None:
        if key := _fold(text):
            units.setdefault(key, _plain(text))

    for _, lines in _source_item_lines(body):
        sentences = [s for line in lines for s in _sentences(line)]
        # Reason: bound the run length — enumerating every run is O(n^2) keys of O(n) length (memory DoS on long items).
        for i in range(len(sentences)):
            for j in range(i, min(len(sentences), i + MAX_SENTENCE_RUN)):
                add(" ".join(sentences[i:j + 1]))
        add(" ".join(lines))
    return units


def snap_to_source(components: list[A2UIComponent], body: str) -> list[A2UIComponent]:
    """
    Restore the exact source wording. A prose text that equals a source sentence (or run of sentences, or line)
    apart from diacritics, punctuation, quotes, digit script or spacing is replaced by the source text itself, so
    a faithful card never carries a re-punctuated variant. Texts that match nothing are left as they are.
    """
    units = _source_units(body)

    def snap(value: Any, label: bool) -> Any:
        if isinstance(value, str):
            exact = units.get(_fold(value))
            if exact is None or exact == _plain(value):
                return value
            return strip_label_colon(exact) if label else exact
        if isinstance(value, list):
            return [snap(v, label) for v in value]
        if isinstance(value, dict):
            return {k: (v if k in _RAW_PROP_KEYS or k in _HIDDEN_PROP_KEYS else snap(v, label)) for k, v in value.items()}
        return value

    for component in components:
        for f in _PROSE_FIELDS.get(component.type, ()):
            if f in component.props:
                component.props = {
                    **component.props,
                    f: snap(component.props[f], f in _LABEL_KEYS.get(component.type, frozenset())),
                }
    return components


# The words that start a step label ("Step 1:", "الخطوة الأولى:"). llm_orchestrator builds its list-marker pattern from them too.
STEP_WORD = r"(?:step|\u0627\u0644\u062e\u0637\u0648\u0629)"
# Reason: neighbouring parts use disjoint character classes, so both label patterns run in linear time. A ".", ")" or dash
# must be followed by a space, so "Step 1.5" is not read as the label "Step 1.".
_STEP_LABEL_RE = re.compile(rf"^\s*{STEP_WORD}\s*([^\s:\uff1a.)\-\u2013\u2014]+)\s*(?:[:\uff1a]\s*|[.)\-\u2013\u2014]\s+)(?=\S)", re.IGNORECASE)
# Any other line label: up to three words and a colon ("Week one:").
_COLON_LABEL_RE = re.compile(r"^\s*[^\s:\uff1a]+(?:\s+[^\s:\uff1a]+){0,2}\s*[:\uff1a]\s+(?=\S)")
_NUMBER_WORDS = {
    _fold(word): n
    for words in (
        "one two three four five six seven eight nine ten eleven twelve",
        "الأولى الثانية الثالثة الرابعة الخامسة السادسة السابعة الثامنة التاسعة العاشرة",
        "الاولى",
    )
    for n, word in enumerate(words.split(), 1)
}


def restore_step_labels(components: list[A2UIComponent], body: str) -> list[A2UIComponent]:
    """
    Give a stepCard back the label of its own source line ("Step one: ..."), which the model drops or makes the card title,
    and which expand_component_specs strips from a steps list. Without it coverage does not find the line on the card and
    adds it again. A card takes a line only when its text (title and description, or the title alone) equals that line with
    or without the label once folded; each line is taken once. A title-only match (the description stays) needs exactly one
    fitting line, so steps sharing a title cannot swap labels. A line with no words after its label is never given to a card.
    `strip_step_labels` removes the label after ordering.
    """
    labelled: list[tuple[set[str], str]] = []
    for kind, lines in _source_item_lines(body):
        for line in map(_plain, lines if kind != "row" else []):
            label = _STEP_LABEL_RE.match(line) or _COLON_LABEL_RE.match(line)
            # Reason: a text of symbols only ("Budget: —") folds to nothing and would match any card titled with a symbol.
            if label and (body_key := _fold(line[label.end():])):
                labelled.append(({_fold(line), body_key}, line))
    for component in components:
        if component.type != "stepCard":
            continue
        title, description = (str(component.props.get(k, "")) for k in ("title", "description"))
        for text, rest in ((f"{title} {description}", ""), (title, description)):
            key = _fold(text)
            hits = [i for i, (keys, _) in enumerate(labelled) if key in keys]
            if hits and (not rest or len(hits) == 1):
                component.props = {**component.props, "title": labelled.pop(hits[0])[1], "description": rest}
                break
    return components


def strip_step_labels(components: list[A2UIComponent]) -> list[A2UIComponent]:
    """
    The web app numbers a run of stepCards from 1, so a "Step N:" title label equal to the card's place in its run says
    the number twice: it is removed. Any other label stays (a run that starts at "Step 3:", "Week one:"). Call it on the
    final component order.
    """
    place = 0
    for component in components:
        place = place + 1 if component.type == "stepCard" else 0
        title = component.props.get("title")
        if place and isinstance(title, str) and (label := _STEP_LABEL_RE.match(title)):
            number = _fold(label.group(1))
            if (int(number) if number.isdecimal() else _NUMBER_WORDS.get(number)) == place:
                component.props = {**component.props, "title": title[label.end():]}
    return components


# A model copy with at most this many character edits (insert / delete / substitute, on the folded text) is a damaged copy of a
# source sentence, not a rewording. An absolute cap, not a ratio: a ratio would allow more damage in a longer sentence.
MAX_COPY_EDITS = 2
MIN_SNAP_CHARS = 20  # shorter pieces are labels / values: one edit changes their meaning, they never snap


def _edit_distance_within(a: str, b: str, limit: int) -> int | None:
    """Levenshtein distance of a and b when it is <= limit, else None (banded DP, stops once the whole band is over the limit)."""
    if abs(len(a) - len(b)) > limit:
        return None
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        low, high = max(1, i - limit), min(len(b), i + limit)
        current = [limit + 1] * (len(b) + 1)
        current[0] = i if i <= limit else limit + 1
        for j in range(low, high + 1):
            current[j] = min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != b[j - 1]))
        if min(current[low - 1:high + 1]) > limit:
            return None
        previous = current
    return previous[len(b)] if previous[len(b)] <= limit else None


def snap_near_copies(components: list[A2UIComponent], body: str) -> list[A2UIComponent]:
    """
    The service copies the source word for word, so a model text that is NOT in the source but is within MAX_COPY_EDITS
    character edits of exactly one source sentence / run of sentences / item is that source text with a typo (a stray Latin
    letter in an Arabic word, a dropped letter, a digit). It is replaced by the source text itself, so the repeat and coverage
    passes see the same text and the damaged copy is never shown next to a restored original. Source is the truth: a one-digit
    change snaps back too. Verbatim texts, pieces under MIN_SNAP_CHARS, texts further away (condensed, reworded) and texts equally
    near two different source texts are left as they are. A multi-line text snaps line by line. A text that equals a source unit only
    after folding (diacritics added or dropped, punctuation) and is not in the raw source also snaps to the exact source text.
    """
    units = _source_units(body)
    haystack = _source_haystack(body)
    raw = _norm(body)

    def resolve(text: str, label: bool) -> str:
        key = _fold(text)
        if len(text.strip()) < MIN_SNAP_CHARS or len(key) < MIN_SNAP_CHARS:
            return text
        if _contains(haystack, key):
            # Reason: the folded match ignores diacritics, so a vowel mark the author never wrote (or one the model dropped) still
            # "matches"; a text that is not in the raw source but equals one source unit once folded is that unit, restored exactly.
            exact = None if _norm(text) in raw else units.get(key)
            return text if exact is None else (strip_label_colon(exact) if label else exact)
        near = {exact for unit, exact in units.items() if _edit_distance_within(key, unit, MAX_COPY_EDITS) is not None}
        return (strip_label_colon(next(iter(near))) if label else next(iter(near))) if len(near) == 1 else text

    def snap(value: Any, label: bool) -> Any:
        if isinstance(value, str):
            return "\n".join(resolve(line, label) for line in value.split("\n")) if "\n" in value else resolve(value, label)
        if isinstance(value, list):
            return [snap(v, label) for v in value]
        if isinstance(value, dict):
            return {k: (v if k in _RAW_PROP_KEYS or k in _HIDDEN_PROP_KEYS else snap(v, label)) for k, v in value.items()}
        return value

    for component in components:
        for f in _TRACE_FIELDS.get(component.type, ()):
            if f in component.props:
                component.props = {**component.props, f: snap(component.props[f], f in _LABEL_KEYS.get(component.type, frozenset()))}
    return components


# Reason: greedy `.*` with no trailing-whitespace group keeps the match linear (a lazy `.+?[ \t]*$` backtracks quadratically
# on a line of spaces); the captured text is stripped by the caller.
_MD_HEADING_RE = re.compile(r"^[ \t]*(#{1,6})[ \t]+(.*)$", re.M)

# Cards whose text sits in positional cells: removing a cell would shift a table's columns.
_POSITIONAL_TYPES = frozenset({"dataTable", "comparisonTable"})


def strip_heading_copies(components: list[A2UIComponent], headings: list[str], body: str = "") -> list[A2UIComponent]:
    """
    A source heading is shown as its own heading component, never as card text. Any visible text piece of a card (a whole
    field, a list item, or one line of a multi-line field) that equals a source heading once folded (case, punctuation, a
    trailing colon, Arabic diacritics) is removed; a card left with no visible text is dropped. Sentences that merely mention
    the heading stay. Heading components, tables and figure values (statCard value) are never touched, and a heading that is
    also a line of the body text is not a heading copy. Enforced in code, so it does not depend on the model.
    """
    keys = {k for h in headings if (k := _fold(h))} - set(_source_units(body))
    if not keys:
        return components

    def is_copy(text: str) -> bool:
        return _fold(text) in keys

    def strip(value: Any) -> Any:
        if isinstance(value, str):
            if "\n" in value:
                return "\n".join(line for line in value.split("\n") if not is_copy(line))
            return "" if is_copy(value) else value
        if isinstance(value, list):
            kept = [strip(v) for v in value]
            return [v for v in kept if any(s.strip() for s in _leaf_strings(v)) or not _leaf_strings(v)]
        if isinstance(value, dict):
            return {k: (v if k in _RAW_PROP_KEYS or k in _HIDDEN_PROP_KEYS or k in _VALUE_PROP_KEYS else strip(v)) for k, v in value.items()}
        return value

    out: list[A2UIComponent] = []
    for component in components:
        if component.type == "heading" or component.type in _POSITIONAL_TYPES:
            out.append(component)
            continue
        props = strip(component.props)
        if props != component.props:
            component.props = props
            # Reason: a card that held only the heading (a headline "Launch plan") would render as an empty placeholder.
            if not any(s.strip() for s in _leaf_strings(props)):
                continue
        out.append(component)
    return out


def _covering_index(text: str, component_leaves: list[list[str]]) -> int | None:
    """Index of the first component whose text holds `text` (folded, whole words); None when none does."""
    key = _fold(text)
    return next((i for i, leaves in enumerate(component_leaves) if any(_contains(leaf, key) for leaf in leaves)), None)


def _extend_leaf(value: Any, neighbour: str, text: str, after: bool) -> tuple[Any, bool]:
    """Join `text` onto the first string leaf that ends (after) / starts (before) with the neighbour sentence."""
    if isinstance(value, str):
        folded = _fold(value)
        if folded and (folded.endswith(neighbour) if after else folded.startswith(neighbour)):
            return (f"{value.rstrip()} {text}" if after else f"{text} {value.lstrip()}"), True
        return value, False
    if isinstance(value, list):
        out = list(value)
        for n, item in enumerate(out):
            out[n], done = _extend_leaf(item, neighbour, text, after)
            if done:
                return out, True
        return value, False
    if isinstance(value, dict):
        out = dict(value)
        for k, item in value.items():
            if k in _RAW_PROP_KEYS or k in _HIDDEN_PROP_KEYS:
                continue
            out[k], done = _extend_leaf(item, neighbour, text, after)
            if done:
                return out, True
    return value, False


def _extend_component(component: A2UIComponent, neighbour: str, text: str, after: bool) -> bool:
    """Add restored source text to the prose card that holds its neighbouring sentence, keeping the line contiguous."""
    fields = _PROSE_FIELDS.get(component.type)
    if fields is None:
        return False
    for f in fields:
        if f in component.props:
            new, done = _extend_leaf(component.props[f], neighbour, text, after)
            if done:
                component.props = {**component.props, f: new}
                return True
    return False


def place_partial_lines(body: str, built: list[A2UIComponent]) -> list[A2UIComponent]:
    """
    Keep faithful cards and restore only what they lack, next to them. A source line some card already
    carries in part (a card holds sentences 1-2 of 3) gets its missing sentences added to the card holding the
    neighbouring sentence (or, when that card cannot take them, as a small bulletList beside it), so the
    line stays contiguous and the cards are not swallowed by a whole-paragraph gap-fill. A label line no
    card carries becomes a title-only headlineCard in front of the card holding the line after it. Lines no
    card touches are left to `coverage_components`. Nothing is reworded; the order of existing cards is untouched.
    """
    component_leaves = [_coverage_leaves([c]) for c in built]
    all_leaves = [leaf for leaves in component_leaves for leaf in leaves]

    def shown(line: str) -> bool:
        """A card holds the line, or at least one sentence of it."""
        return _line_covered(line, all_leaves) or (
            not _label_like(line) and len(_missing_sentences(line, all_leaves)) < len(_sentences(line))
        )

    # Reason: a short line of a block no card shows belongs to that block; it is not the label of the next one.
    items: list[tuple[str, str, bool]] = []
    for kind, item in _source_item_lines(body):
        in_missing_block = len(item) > 1 and not any(map(shown, item))
        items += [(kind, ln, in_missing_block) for ln in item]
    lines = [ln for _, ln, _ in items]
    inserts: list[tuple[int, int, A2UIComponent]] = []  # (position, order, component)
    for n, (kind, line, in_missing_block) in enumerate(items):
        if kind == "row" or (in_missing_block and _label_like(line)):
            continue  # a table row is no label; coverage_components restores a whole table
        if _label_like(line):
            following = _sentences(lines[n + 1]) if n + 1 < len(lines) else []
            nxt = _covering_index(following[0], component_leaves) if following else None
            if nxt is not None and not _line_covered(line, all_leaves):
                inserts.append((nxt, n, A2UIComponent(
                    type="headlineCard", id="headline-card", props={"title": strip_label_colon(_plain(line)), "summary": ""}, zone="content",
                )))
            continue
        sentences = _sentences(line)
        cover = [_covering_index(sent, component_leaves) for sent in sentences]
        if not any(c is not None for c in cover) or all(c is not None for c in cover):
            continue
        k = 0
        while k < len(sentences):
            if cover[k] is not None:
                k += 1
                continue
            end = k
            while end + 1 < len(sentences) and cover[end + 1] is None:
                end += 1
            text = _plain(" ".join(sentences[k:end + 1]))
            if k > 0 and cover[k - 1] is not None and _extend_component(built[cover[k - 1]], _fold(sentences[k - 1]), text, after=True):
                pass
            elif end + 1 < len(sentences) and cover[end + 1] is not None and _extend_component(built[cover[end + 1]], _fold(sentences[end + 1]), text, after=False):
                pass
            else:
                before = next((cover[j] for j in range(k - 1, -1, -1) if cover[j] is not None), None)
                after = next((cover[j] for j in range(end + 1, len(sentences)) if cover[j] is not None), None)
                inserts.append((before + 1 if before is not None else after, n * 1000 + k, _bullet_list([text])))
            k = end + 1
    out = list(built)
    for at, _, component in sorted(inserts, key=lambda t: (t[0], t[1]), reverse=True):
        out.insert(at, component)
    return out


def _source_sentences(body: str) -> list[str]:
    """Sentences (labels included) of every non-table source line, in source order."""
    return [
        sentence
        for _, lines in _source_item_lines(body)
        for line in lines for sentence in _sentences(line) if _fold(sentence)
    ]


def _source_sentence_keys(body: str) -> list[str]:
    """Folded `_source_sentences`."""
    return [_fold(sentence) for sentence in _source_sentences(body)]


def _run_of(record: str, keys: list[str]) -> range | None:
    """The first consecutive source sentences that together are this record."""
    for start in range(len(keys)):
        rest, end = record, start
        while rest and end < len(keys) and f"{rest} ".startswith(f"{keys[end]} "):
            rest, end = rest[len(keys[end]) + 1:], end + 1
        if not rest and end > start:
            return range(start, end)
    return None


def _component_positions(component: A2UIComponent, keys: list[str]) -> list[int]:
    """Ascending source positions of the source sentences a component's text carries."""
    # Reason: a record is a run of whole source lines; its label ("Pros") can also stand elsewhere, so only the run is its place.
    records = [" ".join(map(str, row)) for row in component.props["rows"]] if component.type == "dataTable" else _record_texts(component)
    if component.type in _POSITIONAL_TYPES and (run := _run_of(_fold(" ".join(records)), keys)):
        return list(run)  # two tables can share a row; all rows together name the table
    if runs := [run for text in records if (run := _run_of(_fold(text), keys))]:
        return sorted({n for run in runs for n in run})
    found: set[int] = set()
    leaves = _coverage_leaves([component])
    # Reason: a card may split one source sentence across fields ("title: description"); its joined text carries it.
    for leaf in [*leaves, " ".join(leaves)] if len(leaves) > 1 else leaves:
        # Reason: a leaf that IS a source line is that line only; it is not also a later label it merely starts with.
        whole = {n for n, key in enumerate(keys) if leaf == key}
        found |= whole
        for n, key in enumerate(keys):
            if len(key.split()) >= MIN_SUBSTRING_WORDS:
                hit = _contains(leaf, key)
            else:  # a label is a leaf of its own (or opens one), never a word found inside a sentence
                hit = not whole and (leaf == key or leaf.startswith(key + " "))
            if hit:
                found.add(n)
    return sorted(found)


def order_violations(body: str, components: list[A2UIComponent]) -> list[str]:
    """
    Source sentences shown (first occurrence) after a LATER source sentence. Empty when the component
    order follows the source order. Used by the order tests and the replay report.
    """
    keys = _source_sentence_keys(body)
    seen: set[int] = set()
    top = -1
    out: list[str] = []
    for component in components:
        if component.type == "heading":
            continue
        for n in _component_positions(component, keys):
            if n in seen:
                continue
            seen.add(n)
            if n < top:
                out.append(keys[n])
            top = max(top, n)
    return out


def _sort_key(positions: list[int], keys: list[str]) -> int | None:
    """Where a card belongs: its first SENTENCE (a label repeated on several cards does not pull them together)."""
    sentences = [n for n in positions if len(keys[n].split()) >= MIN_SUBSTRING_WORDS]
    return min(sentences or positions, default=None)


def _own_positions(found: list[list[int]], keys: list[str]) -> list[list[int]]:
    """
    One place for each line of a card, when the note has the line more than once: the copy nearest to the card's other lines,
    or, for a card with no other line, the next copy no card has. `found` = the positions of each card.
    """
    copies = Counter(keys)
    if len(copies) == len(keys):
        return found
    out = [list(positions) for positions in found]
    taken: set[int] = set()
    alone: list[int] = []
    for i, positions in enumerate(found):
        single = [n for n in positions if copies[keys[n]] == 1]
        if not single:
            alone.append(i)
            continue
        nearest: dict[str, int] = {}
        for n in positions:
            best = nearest.get(keys[n])
            if best is None or abs(n - single[0]) < abs(best - single[0]):
                nearest[keys[n]] = n
        out[i] = sorted(nearest.values())
        taken.update(out[i])
    for i in alone:
        first: dict[str, int] = {}
        for n in found[i]:
            if keys[n] not in first or (first[keys[n]] in taken and n not in taken):
                first[keys[n]] = n
        out[i] = sorted(first.values())
        taken.update(out[i])
    return out


def order_by_source(components: list[A2UIComponent], body: str) -> list[A2UIComponent]:
    """
    Final order = source order. Each component sits at the source position of the first sentence it carries;
    a gap-fill bulletList whose items come from different places is split so each item takes its own place
    (adjacent pieces of one list are joined again). A component carrying no source sentence (a figure, a
    table) stays right after the component before it. The section heading stays first. Nothing is changed
    but the order.
    """
    keys = _source_sentence_keys(body)
    ranked: list[tuple[int, int, A2UIComponent, int]] = []  # (position, tie-break, component, origin)
    split: list[tuple[int, A2UIComponent]] = []
    last = -1
    placed_headings: set[int] = set()
    for origin, component in enumerate(components):
        items = component.props.get("items")
        if component.type == "bulletList" and isinstance(items, list) and len(items) > 1:
            pieces = [
                A2UIComponent(type="bulletList", id=component.id, props={**component.props, "items": [item]}, zone=component.zone, layout=component.layout)
                for item in items
            ]
        else:
            pieces = [component]
        split += [(origin, piece) for piece in pieces]
    places = _own_positions([_component_positions(piece, keys) for _, piece in split], keys)
    for (origin, piece), positions in zip(split, places):
        position = _sort_key(positions, keys)
        if piece.type == "heading":
            # Reason: a heading whose line is in the body (a sub-heading) sits at that line; the section heading is not in it and goes first.
            key = _fold(str(piece.props.get("text", "")))
            at = next((n for n, k in enumerate(keys) if k == key and n not in placed_headings), None)
            position = -1 if at is None else at
            if at is not None:
                placed_headings.add(at)
        elif position is None:
            position = last
        else:
            last = position
        ranked.append((position, len(ranked), piece, origin))
    ranked.sort(key=lambda u: (u[0], u[1]))
    out = _merge_pieces(ranked)
    return _hoist_labels(out, body, keys)


def _merge_pieces(ranked: list[tuple[int, int, A2UIComponent, int]]) -> list[A2UIComponent]:
    out: list[A2UIComponent] = []
    previous_origin = None
    for _, _, piece, origin in ranked:
        if out and previous_origin == origin and piece.type == "bulletList" and out[-1].type == "bulletList":
            out[-1].props = {**out[-1].props, "items": [*out[-1].props["items"], *piece.props["items"]]}
        else:
            out.append(piece)
        previous_origin = origin
    return out


def _hoist_labels(components: list[A2UIComponent], body: str, keys: list[str]) -> list[A2UIComponent]:
    """
    A card can carry a label together with a LATER sentence while the sentences right after the label sit on
    other cards ("label / s1 / s2" shown as s1, then "label + s2"). The label is then shown first, as a
    title-only card in front of the first card that holds text after it; a calloutCard that repeated the label
    as its title loses that duplicate. Only text order changes; no word is added or lost.
    """
    sentences = _source_sentences(body)
    seen: set[int] = set()
    top = -1
    inserts: list[tuple[int, int]] = []  # (index in components, source position of the label)
    for i, component in enumerate(components):
        if component.type in ("heading", "statCard"):
            continue  # a heading has its own place, and the short line on a number card is the card, not a label
        for n in _component_positions(component, keys):
            if n not in seen and n < top and len(keys[n].split()) < MIN_SUBSTRING_WORDS:
                at = next(j for j, c in enumerate(components) if any(m > n for m in _component_positions(c, keys)))
                inserts.append((at, n))
                if component.type == "calloutCard" and _fold(str(component.props.get("title", ""))) == keys[n]:
                    component.props = {**component.props, "title": ""}
            seen.add(n)
            top = max(top, n)
    out = list(components)
    for at, n in sorted(inserts, key=lambda t: (t[0], t[1]), reverse=True):
        out.insert(at, A2UIComponent(
            type="headlineCard", id="headline-card", props={"title": strip_label_colon(_plain(sentences[n])), "summary": ""}, zone="content",
        ))
    return out


async def _build_section(
    title: str,
    body: str,
    select_fn: SelectFn,
    build_fn: Callable[[dict, dict], A2UIComponent | None],
    expand_fn: Callable[[list[dict]], list[dict]],
    apply_fn: Callable[[A2UIComponent, dict], A2UIComponent],
    semaphore: asyncio.Semaphore,
    level: int = 2,
    section_id: str = "s0",
) -> list[A2UIComponent]:
    analysis = {"document_type": "report", "title": title, "sections": [title] if title else []}
    layout = {"layout_type": "summary_layout", "confidence": 1.0, "reasoning": "report section"}
    built: list[A2UIComponent] = []
    heading = (
        [A2UIComponent(type="heading", id="heading", props={"text": strip_label_colon(title), "level": level}, zone="content")]
        if title else []
    )
    # Reason: a heading with no body has nothing to structure; the selector returns no
    # components for it and that failed the whole request.
    if not body.strip():
        return heading
    # Reason: a failed section must fail the request (caller retries the whole step), never ship degraded.
    async with semaphore:
        text = f"## {title}\n\n{body}" if title else body
        specs = await select_fn(analysis, layout, text, SECTION_INSTRUCTIONS)
    for spec in expand_fn(specs):
        component = build_fn(spec, {**analysis, "source_text": text})
        if component:
            built.append(clean_component(apply_fn(component, spec)))

    # Reason: coverage runs on the built components; the repeat/blank pass then runs over everything
    # (LLM output + gap-fill) so a paragraph split across components and gap-filled whole shows once.
    # Reason: paraphrased LLM text is dropped BEFORE coverage so gap-fill restores the verbatim source.
    # Reason: a damaged copy of a source sentence snaps back to it first, so it is neither dropped as untraceable nor restored beside it.
    # Reason: headings inside the section (sub-headings; any heading inside a pseudo-chunk) are heading components, as in short
    # mode: the model sees them for context, every content pass runs on the text without them, and their copies are stripped in code.
    inner = [(len(m.group(1)), m.group(2).strip()) for m in _MD_HEADING_RE.finditer(body) if _fold(m.group(2))]
    prose = _MD_HEADING_RE.sub("", body) if inner else body
    built = restore_step_labels(snap_near_copies(drop_broken_records(add_number_cards(built, body), body), prose), prose)
    built = place_partial_lines(prose, snap_to_source(drop_untraceable_components(built, prose), prose))
    built = strip_heading_copies(built, [text for _, text in inner], prose)
    gap_filled = drop_empty_components([*built, *coverage_components(prose, built)])
    # Reason: before the repeat pass, which would cut a list that shows a whole run of steps down to the lines the run lacks.
    body_components = drop_repeated_prose(drop_steps_echoed_by_lists(gap_filled), prose)
    # Reason: the repeat pass can leave a label card behind the body it labels.
    body_components = place_labels_before_bodies(body_components, prose)
    # Reason: again after the repeat pass, because it can move a survivor next to the cards that echo it.
    body_components = drop_steps_echoed_by_lists(body_components)
    subheadings = [
        A2UIComponent(type="heading", id=f"subheading-{n}", props={"text": strip_label_colon(text.strip()), "level": level}, zone="content")
        for n, (level, text) in enumerate(inner)
    ]
    # Reason: ordered on the full body, where each sub-heading line has its source position.
    ordered = name_cards(order_by_source(drop_duplicate_components([*heading, *subheadings, *body_components]), body))
    if late := order_violations(body, ordered):
        logger.warning(f"[ORDER] section {section_id}: {len(late)} sentence(s) still out of source order")
    # Reason: labels go after the title dedupe, which would blank two steps left with the same text.
    return group_short_rows(strip_step_labels(dedupe_repeated_titles(ordered, prose)), section_id)


def _opening(preamble: str) -> list[A2UIComponent]:
    """Text before the first `##`: title line -> level-1 heading, remaining lines kept as the intro."""
    out: list[A2UIComponent] = []
    rest = preamble.strip()
    m = re.match(r"#\s+(.+)", rest)
    if m:
        out.append(A2UIComponent(type="heading", id="heading", props={"text": strip_label_colon(m.group(1).strip()), "level": 1}, zone="content"))
        rest = rest[m.end():]
    return [*out, *coverage_components(rest, [])]


async def orchestrate_sections(
    markdown: str,
    select_fn: SelectFn,
    build_fn: Callable[[dict, dict], A2UIComponent | None],
    expand_fn: Callable[[list[dict]], list[dict]],
    apply_fn: Callable[[A2UIComponent, dict], A2UIComponent],
) -> AsyncGenerator[A2UIComponent, None]:
    """Yield components section by section, in document order, with unique ids."""
    preamble, sections = split_report(markdown)
    if len(sections) >= MIN_SECTIONS:
        jobs = [(t, b) for t, b in sections]
        opening = _opening(preamble)
    else:  # no usable structure: lossless pseudo-sections, no invented headings
        jobs = [("", chunk) for chunk in split_pseudo_sections(markdown)]
        opening = []
    semaphore = asyncio.Semaphore(MAX_CONCURRENCY)
    results = [opening, *await asyncio.gather(*[
        _build_section(t, b, select_fn, build_fn, expand_fn, apply_fn, semaphore, section_id=f"s{n}") for n, (t, b) in enumerate(jobs, 1)
    ])]
    n = 0
    for group in results:
        for component in group:
            n += 1
            # Reason: sections build concurrently; per-task id counters would collide.
            component.id = f"{component.type}-{n}"
            yield component
