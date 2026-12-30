"""
Reading figures: a number together with its sign, its percent and its scale ("-5%", "$1.2 million", "٥ مليارات").

Used to check that a figure a model wrote is the figure the text has. A figure is shown as the text writes it.
"""

import re
from typing import NamedTuple

# One character to one character, so a position in the read text is a position in the text itself.
_READ = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫٬٪−\u00a0\u202f", "01234567890123456789.,%-  ")
PERCENT = r"%|per\s?cent\b|بالم[ائ]*ة|في الم[ائ]*ة"
_SCALES = {
    3: r"k\b|thousands?\b|ألفا?\b|آلاف\b|الاف\b",
    6: r"mn?\b|millions?\b|مليونا?\b|ملايين\b",
    9: r"bn?\b|billions?\b|مليارا?\b|مليارات\b",
}
_FIGURE_RE = re.compile(
    r"(?P<currency>[$€£]\s?)?(?P<number>\d+(?:[.,]\d+)*)"
    rf"(?:\s?(?P<percent>{PERCENT})|\s?(?P<scale>{'|'.join(_SCALES.values())}))?", re.I,
)
# A figure written in words: it has no digit to compare, so it counts only as a whole phrase that names a number or a percent.
_NUMBER_WORD_RE = re.compile(
    rf"\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\w+teen|\w+ty|hundreds?|thousands?|millions?|billions?"
    rf"|dozens?|half|twice|double|triple|third|quarter)\b|{PERCENT}"
    r"|\b(?:واحدة?|اثن(?:ان|ين)|ثلاثة?|أربعة?|خمسة?|ستة?|سبعة?|ثماني?ة?|تسعة?|عشرة?|(?:عشر|ثلاث|أربع|خمس|ست|سبع|ثمان|تسع)(?:ون|ين)"
    r"|مئة|مائة|مئات|ألف|آلاف|مليون|ملايين|مليار|مليارات|نصف|ربع|ثلث|ضعف)\b", re.I,
)


class Figure(NamedTuple):
    start: int
    end: int
    number: str
    percent: bool
    scale: int
    negative: bool

    def shows(self, wanted: "Figure") -> bool:
        """This figure of the text is the one a model means: a percent or scale it names must be here, and what it leaves out is shown."""
        return self.number == wanted.number and (self.percent or not wanted.percent) and wanted.scale in (0, self.scale)


def _read(text: str) -> str:
    return text.translate(_READ)


def _number(text: str) -> str:
    text = re.sub(r",(?=\d{3}(?!\d))", "", text)
    return text.rstrip("0").rstrip(".") if "." in text else text


def read_figures(text: str) -> list[Figure]:
    """The figures of a text. A part of a range, a fraction, a date, a time or a phone number is not one."""
    text = _read(text)
    out: list[Figure] = []
    for m in _FIGURE_RE.finditer(text):
        start, end = m.start(), m.end()
        before, after = text[max(0, start - 4):start], text[end:end + 4]
        if re.search(r"[\d%]-$|\d\s-\s?$|[\d%][–—]$|\d[/:.,]$", before) or re.match(r"\s?-\s?\d|[–—]\d|[/:.,]\d|[A-Za-z]", after):
            continue
        negative = bool(re.search(r"(?:^|[\s(])-$", before))
        scale = next((n for n, words in _SCALES.items() if m["scale"] and re.fullmatch(words, m["scale"], re.I)), 0)
        out.append(Figure(start - negative, end, _number(m["number"]), bool(m["percent"]), scale, negative))
    return out


def _words(text: str) -> str:
    """A pattern for the words around a figure; the spaces may differ."""
    return r"\s*".join(map(re.escape, text.split()))


def find_figure(text: str, value: str, figures: list[Figure] | None = None) -> tuple[str, bool] | None:
    """
    The figure `value` as `text` writes it, and whether the words around it ("SAR") are there too; None when the text does not
    have it. `figures` = read_figures(text), when the caller has them.
    """
    plain, value = _read(text), _read(value).strip()
    wanted = read_figures(value)
    if len(wanted) == 1:
        lead, tail = _words(value[:wanted[0].start].strip(" +~<>")), _words(value[wanted[0].end:])
        loose: Figure | None = None
        for figure in read_figures(text) if figures is None else figures:
            if not figure.shows(wanted[0]):
                continue
            left = re.search(rf"(?<!\w){lead}\s*$", plain[max(0, figure.start - len(value) - 8):figure.start], re.I) if lead else None
            right = re.compile(rf"\s*{tail}(?!\w)", re.I).match(plain, figure.end) if tail else None
            if (left or not lead) and (right or not tail):
                return text[figure.start - (len(left[0]) if left else 0):right.end() if right else figure.end], True
            loose = loose or figure
        return (text[loose.start:loose.end], False) if loose else None
    # Reason: a range, a fraction or a date is one figure only as a whole; words are one only when they name a number.
    if not value or not (re.search(r"\d", value) or _NUMBER_WORD_RE.search(value)):
        return None
    match = re.search(rf"(?<![\w.,/:-]){_words(value)}(?!\w|\s?%|[.,/:-]\d)", plain, re.I)
    return (text[match.start():match.end()], True) if match else None
