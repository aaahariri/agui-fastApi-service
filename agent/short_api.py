"""
POST /generate/short: a shorter version of a component's text, for the Card and Deck formats.

The caller sends the FINAL components of one section with a per-type, per-field character budget. Only fields over
their budget go to the model; a stat `value` never does. Every result is checked in code (length, numbers, Latin and
digit tokens, script, form). A component that fails any check gets no short and is listed in `rejected` with the
first reason; the caller then falls back to its extractive short. The full text is never changed.

Reason: this prompt lives here, not in prompts.py, so the section prompts and their verbatim rule cannot drift toward
shortening (decision memo .workspace/plans/short-text-generation-decision.md, section 3).
"""

import json
import os
import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, field_validator
from starlette.requests import Request
from starlette.responses import JSONResponse

import llm_orchestrator
from figures import PERCENT, read_figures
from logger import logger
from section_api import serve
from section_orchestrator import MAX_INPUT_CHARS, InputTooLongError, _DIACRITICS_RE, _DIGITS

# A short may run over its budget by max(OVERSHOOT_MIN_CHARS, OVERSHOOT_SHARE of the budget) per field or item.
# Reason: the client has overflow steps for a small overshoot, so it is not worth losing the whole short.
OVERSHOOT_MIN_CHARS = 2
OVERSHOOT_SHARE = 0.05
# A short must be at most this share of the full text's visible length (at least 15% shorter).
MAX_SHARE_OF_FULL = 0.85
# Script check: an Arabic full text needs at least this share of Arabic letters in the short; a Latin one at most
# 1 - this. Reason: a short that keeps a Latin name can drop under the full text's share without changing language.
MIN_MAIN_SCRIPT_SHARE = 0.3
MAX_COMPONENTS = 100
NEVER_SENT = frozenset({"value"})

_NUMBER_RE = re.compile(r"\d+(?:[.,٫٬]\d+)*")
# Reason: the Arabic decimal and thousands separators compare as "." and ",", like the digits.
_SEPARATORS = str.maketrans("٫٬", ".,")
_LATIN_RUN_RE = re.compile(r"[0-9a-zÀ-ɏ]+")
_ARABIC_LETTER_RE = re.compile(r"[ء-يٱ-ۓۺ-ۿ]")
_LATIN_LETTER_RE = re.compile(r"[A-Za-zÀ-ɏ]")
_DIGIT_SCRIPTS = (("latin", re.compile(r"[0-9]")), ("arabic-indic", re.compile(r"[٠-٩]")),
                  ("extended-arabic-indic", re.compile(r"[۰-۹]")))
_LATIN_WORD_RE = re.compile(r"[0-9A-Za-zÀ-ɏ]+")
_SENTENCE_END = ".!?:؟\n"
_FORBIDDEN = (("em dash", "—"), ("en dash", "–"), ("ellipsis", "…"), ("ellipsis", "..."))

Text = str | list[str]

SHORT_SYSTEM_PROMPT = """You shorten the text of presentation cards so each piece fits a small card or slide.

Rules (every rule is checked in code; a result that breaks one is thrown away):
- Write in the same language as the input. Do not translate. Arabic input gets Modern Standard Arabic (Fusha), never dialect.
- Keep the meaning and the most important facts. Drop detail, examples and repetition; never add a fact.
- Copy every number, percentage, date, currency amount and name exactly as written, in the same digit script. Never round, convert or rewrite a number, and never write a number the input does not contain.
- Keep every Latin-script word you use (names, brands, acronyms) exactly as written in the input.
- Each field must fit its max_chars and be clearly shorter than the input. A list field keeps the same number of items, in the same order, and each item fits max_chars.
- Write complete phrases or sentences. Do not use an em dash, an en dash or an ellipsis, and do not end with "...".

Output: JSON only, no prose and no code fences, in this exact shape:
{"<component id>": {"<field>": "<short text>" or ["<item>", ...]}}
Return every component id and exactly the fields you were given for it."""


# ---------- pure validators (each returns None when the text passes, or the reason) ----------

def visible_length(text: str) -> int:
    """Characters that take width: tashkeel and tatweel removed, whitespace runs collapsed."""
    return len(" ".join(_DIACRITICS_RE.sub("", text).split()))


def _allowed(budget: int) -> int:
    return budget + max(OVERSHOOT_MIN_CHARS, int(budget * OVERSHOOT_SHARE))


def check_length(short: str, full: str, budget: int) -> str | None:
    size = visible_length(short)
    if size > _allowed(budget):
        return f"over budget ({size} > {budget})"
    if size > visible_length(full) * MAX_SHARE_OF_FULL:
        return "not at least 15% shorter"
    return None


def _numbers(text: str) -> set[str]:
    return set(_NUMBER_RE.findall(text.translate(_DIGITS).translate(_SEPARATORS)))


def _signed_figures(text: str) -> set[tuple]:
    return {(f.number, f.percent, f.scale, f.negative) for f in read_figures(text)}


def _worded_percents(text: str) -> set[str]:
    """The word before each percentage that has no digits ("fifty percent")."""
    return {m[1].casefold() for m in re.finditer(rf"(?<![^\W\d])([^\W\d]{{1,40}})\s(?:{PERCENT})", _DIACRITICS_RE.sub("", text), re.I)}


def _digit_scripts(text: str) -> set[str]:
    return {name for name, pattern in _DIGIT_SCRIPTS if pattern.search(text)}


def check_numbers(short: str, full: str) -> str | None:
    """
    Every number in the short is a whole number of the full text (digits folded), written in a digit script it uses, and every
    figure keeps the sign, percent and scale it has there ("-5%" is not "5%", "3 billion" is not "3 million").
    """
    if extra := _numbers(short) - _numbers(full):
        return f"{len(extra)} number(s) not in the full text"
    if extra := _signed_figures(short) - _signed_figures(full):
        return f"{len(extra)} figure(s) with another sign, percent or scale"
    if extra := _worded_percents(short) - _worded_percents(full):
        return f"{len(extra)} percentage(s) in words not in the full text"
    if _digit_scripts(short) - _digit_scripts(full):
        return "digit script changed"
    return None


def _latin_runs(text: str) -> set[str]:
    return set(_LATIN_RUN_RE.findall(_DIACRITICS_RE.sub("", text).translate(_DIGITS).casefold()))


def _checked_latin_runs(text: str) -> set[str]:
    """Runs that look like a name or code: with a digit, ALL-CAPS (2+ letters), or capitalized and not sentence-first."""
    plain = _DIACRITICS_RE.sub("", text).translate(_DIGITS)
    runs: set[str] = set()
    for match in _LATIN_WORD_RE.finditer(plain):
        word = match.group()
        before = plain[:match.start()].rstrip(" \t")
        sentence_first = not before or before[-1] in _SENTENCE_END
        # Reason: "$890" and "47%" arrive as the digit runs "890" and "47".
        if any(c.isdigit() for c in word) or (len(word) >= 2 and word.isupper()) \
                or (len(word) >= 2 and word[0].isupper() and not sentence_first):
            runs.add(word.casefold())
    return runs


def check_latin_tokens(short: str, full: str) -> str | None:
    """Names, brands, codes and figures of the short are whole runs of the full text.

    A mainly Latin (English) full text lets ordinary words paraphrase, so only digit runs, ALL-CAPS tokens and
    capitalized non-sentence-first words are checked. A mainly Arabic full text checks every Latin run.
    """
    share = _arabic_share(full)
    runs = _latin_runs(short) if share is not None and share >= 0.5 else _checked_latin_runs(short)
    if extra := runs - _latin_runs(full):
        return f"{len(extra)} Latin or digit token(s) not in the full text"
    return None


def check_figures(short: str, full: str) -> str | None:
    """A full text with numbers keeps at least one of them in the short."""
    if _numbers(full) and not _numbers(short):
        return "dropped all figures"
    return None


def _arabic_share(text: str) -> float | None:
    arabic, latin = len(_ARABIC_LETTER_RE.findall(text)), len(_LATIN_LETTER_RE.findall(text))
    return arabic / (arabic + latin) if arabic + latin else None


def check_script(short: str, full: str) -> str | None:
    """The short is written in the full text's main script (Arabic when at least half its letters are Arabic)."""
    full_share = _arabic_share(full)
    if full_share is None:
        return None
    share = _arabic_share(short)
    if share is None:
        return "no letters"
    if full_share >= 0.5 and share < MIN_MAIN_SCRIPT_SHARE:
        return "script differs from the full text"
    if full_share < 0.5 and share > 1 - MIN_MAIN_SCRIPT_SHARE:
        return "script differs from the full text"
    return None


def check_form(short: str) -> str | None:
    if not visible_length(short):
        return "empty"
    for name, mark in _FORBIDDEN:
        if mark in short:
            return f"contains {name}"
    return None


def check_field(short: Any, full: Text, budget: int) -> str | None:
    """All checks for one field. A list field keeps its item count; budget is per item, 15% is on the whole list."""
    if isinstance(full, str):
        if not isinstance(short, str):
            return "wrong field type"
        return check_form(short) or check_numbers(short, full) or check_figures(short, full) \
            or check_latin_tokens(short, full) or check_script(short, full) or check_length(short, full, budget)
    if not isinstance(short, list) or not all(isinstance(s, str) for s in short):
        return "wrong field type"
    if len(short) != len(full):
        return f"item count changed ({len(short)} != {len(full)})"
    whole_full = "\n".join(full)
    if reason := check_figures("\n".join(short), whole_full):
        return reason
    for part in short:
        if reason := check_form(part) or check_numbers(part, whole_full) or check_latin_tokens(part, whole_full) \
                or check_script(part, whole_full):
            return reason
        if visible_length(part) > _allowed(budget):
            return f"over budget ({visible_length(part)} > {budget})"
    if sum(map(visible_length, short)) > sum(map(visible_length, full)) * MAX_SHARE_OF_FULL:
        return "not at least 15% shorter"
    return None


# ---------- contract ----------

class ShortComponent(BaseModel):
    id: str = Field(min_length=1)
    type: str = Field(min_length=1)
    props: dict[str, Any]


Budget = Annotated[int, Field(ge=1, le=5000)]


class ShortRequest(BaseModel):
    lang: Literal["ar", "en"]
    components: list[ShortComponent] = Field(min_length=1, max_length=MAX_COMPONENTS)
    # Component type -> prop name -> max visible characters (per item for a list prop).
    budgets: dict[str, dict[str, Budget]]

    @field_validator("components")
    @classmethod
    def _unique_ids(cls, components: list[ShortComponent]) -> list[ShortComponent]:
        if len({c.id for c in components}) != len(components):
            raise ValueError("component ids must be unique")
        return components

    @field_validator("budgets")
    @classmethod
    def _no_never_sent(cls, budgets: dict[str, dict[str, int]]) -> dict[str, dict[str, int]]:
        for kind, fields in budgets.items():
            if bad := NEVER_SENT & fields.keys():
                raise ValueError(f"{kind}: {sorted(bad)} is never shortened")
        return budgets


def _is_text(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    return isinstance(value, list) and bool(value) and all(isinstance(v, str) and v.strip() for v in value)


def _over_budget(value: Text, budget: int) -> bool:
    return any(visible_length(v) > budget for v in ([value] if isinstance(value, str) else value))


def fields_to_send(component: ShortComponent, budgets: dict[str, dict[str, int]]) -> dict[str, tuple[Text, int]]:
    """The component's budgeted text fields that are over budget: {field: (full text, budget)}. Never a stat value."""
    out: dict[str, tuple[Text, int]] = {}
    for field, budget in budgets.get(component.type, {}).items():
        value = component.props.get(field)
        if field not in NEVER_SENT and _is_text(value) and _over_budget(value, budget):
            out[field] = (value, budget)
    return out


def build_prompt(lang: str, work: dict[str, tuple[str, dict[str, tuple[Text, int]]]]) -> str:
    payload = {
        cid: {"type": kind, "fields": {f: {"text": text, "max_chars": budget} for f, (text, budget) in fields.items()}}
        for cid, (kind, fields) in work.items()
    }
    language = "Arabic (Modern Standard Arabic, Fusha)" if lang == "ar" else "English"
    return f"Language: {language}. Shorten each field below.\n\nINPUT:\n{json.dumps(payload, ensure_ascii=False)}"


def validate_reply(reply: Any, work: dict[str, tuple[str, dict[str, tuple[Text, int]]]]) -> tuple[dict, dict]:
    """Split the model reply into valid shorts and rejections. Every id in `work` lands in exactly one of them."""
    short: dict[str, dict[str, Text]] = {}
    rejected: dict[str, str] = {}
    if not isinstance(reply, dict):
        return {}, {cid: "invalid model output" for cid in work}
    for cid, (_, fields) in work.items():
        got = reply.get(cid)
        if not isinstance(got, dict):
            rejected[cid] = "missing or invalid in model output"
            continue
        if set(got) != set(fields):
            rejected[cid] = "fields differ from the fields sent"
            continue
        reason = next((f"{f}: {r}" for f, (full, budget) in fields.items() if (r := check_field(got[f], full, budget))), None)
        if reason:
            rejected[cid] = reason
        else:
            short[cid] = {f: got[f] for f in fields}
    return short, rejected


async def shorten(req: ShortRequest) -> dict:
    work: dict[str, tuple[str, dict[str, tuple[Text, int]]]] = {}
    rejected: dict[str, str] = {}
    for component in req.components:
        if fields := fields_to_send(component, req.budgets):
            work[component.id] = (component.type, fields)
        else:
            rejected[component.id] = "nothing over budget"
    size = sum(len(part) for _, fields in work.values() for text, _ in fields.values() for part in ([text] if isinstance(text, str) else text))
    if size > MAX_INPUT_CHARS:
        raise InputTooLongError(f"Text is {size} chars (limit {MAX_INPUT_CHARS}); send fewer components.")
    short: dict[str, dict[str, Text]] = {}
    if work:
        model = os.getenv("SHORT_MODEL") or os.getenv("COMPONENT_MODEL")
        # Reason: looked up on the module at call time so the backend switch (Codex locally) and test fakes apply.
        response = await llm_orchestrator.call_llm(
            build_prompt(req.lang, work), SHORT_SYSTEM_PROMPT, max_tokens=16000, temperature=0.3,
            **({"model": model} if model else {}),
        )
        parsed = llm_orchestrator.extract_json_from_response(response)
        short, failed = validate_reply(parsed or None, work)
        rejected.update(failed)
    logger.info(f"[short] components={len(req.components)} sent={len(work)} short={len(short)} rejected={len(rejected)}")
    return {"short": short, "rejected": rejected}


async def short_response(request: Request) -> JSONResponse:
    return await serve(request, "/generate/short", ShortRequest, shorten)
