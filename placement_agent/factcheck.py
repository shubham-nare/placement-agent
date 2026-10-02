"""Checks that every number in a tailored bullet comes from the verified point(s) it was built from.

Pure functions, no LLM. A number is compared by value, unit and qualifier:

- Value: thousands separators (1,200 and 1,20,000), scale words (15K, 4.5 lakh, 2M, 1.2 Cr) and
  number words (three, twenty) are normalised, so "15K" matches "15,000" and "doubled" matches "2x".
- Unit: %, x, Rs, $, hr, min, day, week, month, year, pp, LPA. "35" does not match "35%".
- Ranges: in "77-98%" or "2 to 3 hrs" the unit applies to both ends, so both are checked.
- Qualifiers: a draft may weaken a number but never strengthen it. "~35%" is fine when the source
  says "35%", but "35%" is not fine when the source says "~35%". Likewise "1,200" is fine for a
  source "1,200+", but "1,200+" is not fine for a source "1,200".
- Tokens that mix letters and digits (Q3, B2B, GPT4) must appear as written.

Dropping a number is allowed; adding or changing one is not.
"""

import re
from dataclasses import dataclass
from decimal import Decimal

WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen"
    " sixteen seventeen eighteen nineteen twenty".split())}
WORDS.update({"thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90})
del WORDS["zero"], WORDS["one"]  # "one of the ..." is wording, not a claim

MULTIPLIERS = {"double": 2, "doubled": 2, "doubling": 2, "twice": 2,
               "triple": 3, "tripled": 3, "tripling": 3, "thrice": 3}

SCALES = {"k": 10**3, "thousand": 10**3, "m": 10**6, "mn": 10**6, "million": 10**6,
          "bn": 10**9, "billion": 10**9, "l": 10**5, "lakh": 10**5, "lakhs": 10**5, "lac": 10**5,
          "lacs": 10**5, "cr": 10**7, "crore": 10**7, "crores": 10**7}

# (pattern, normalised unit); longer spellings first.
UNITS = [
    (r"percentage points?|pp", "pp"),
    (r"%|percent|per cent", "%"),
    (r"[xX×]|times|fold", "x"),
    (r"[Hh]ours?|[Hh]rs?|h", "hr"),
    (r"min(?:ute)?s?", "min"),
    (r"ms|milliseconds?", "ms"),
    (r"sec(?:ond)?s?", "sec"),
    (r"days?", "day"),
    (r"weeks?|wks?", "week"),
    (r"months?|mos?", "month"),
    (r"years?|yrs?", "year"),
    (r"LPA", "LPA"),
    (r"rupees?", "Rs"),
]
CURRENCIES = {"rs": "Rs", "rs.": "Rs", "inr": "Rs", "₹": "Rs", "$": "$", "usd": "$"}

_WORD_ALT = "|".join(sorted(WORDS, key=len, reverse=True))
_UNIT_ALT = "|".join(f"(?:{p})" for p, _ in UNITS)

NUMBER_RE = re.compile(rf"""
    (?<![A-Za-z\d.])
    (?P<approx>(?:~|≈|∼)\s*|(?i:approx\.?|approximately|about|around|roughly|nearly|almost)\s+)?
    (?:(?P<cur>Rs\.?|INR|₹|\$|USD)\s*)?
    (?P<num>\d{{1,3}}(?:,\d{{2,3}})*,\d{{3}}(?:\.\d+)?|\d+(?:\.\d+)?|(?i:{_WORD_ALT})(?![A-Za-z]))
    (?:(?P<scale1>[kKML])(?![A-Za-z])
       |\s*(?P<scale2>thousand|million|mn|bn|billion|lakhs?|lacs?|[Cc]r(?:ores?)?)(?![A-Za-z]))?
    (?P<plus1>\+)?
    (?:(?:-|\s*)(?P<unit>{_UNIT_ALT})(?![A-Za-z]))?
    (?P<plus2>\+)?
""", re.VERBOSE)
MULTIPLIER_RE = re.compile(rf"(?<![A-Za-z])(?i:{'|'.join(MULTIPLIERS)})(?![A-Za-z])")
IDENT_RE = re.compile(r"(?<![\w.])(?!(?:Rs|INR|USD)\d)[A-Za-z]+\d\w*")
RANGE_GAP_RE = re.compile(r"\s*(?:-|–|—|to)\s*")


@dataclass
class Num:
    text: str                 # as written, plus the unit when it came from the other end of a range
    value: Decimal | None     # None for letter-digit tokens like "Q3"
    unit: str = ""            # normalised unit, or the token itself (lowercased) for letter-digit tokens
    approx: bool = False      # "~35%", "about 35%"
    plus: bool = False        # "1,200+"
    scale: int = 1
    start: int = 0
    end: int = 0


def extract_numbers(text: str) -> list[Num]:
    nums = [_from_match(m) for m in NUMBER_RE.finditer(text)]
    nums += [Num(m.group(), Decimal(MULTIPLIERS[m.group().lower()]), "x", start=m.start(), end=m.end())
             for m in MULTIPLIER_RE.finditer(text)]
    nums += [Num(m.group(), None, m.group().lower(), start=m.start(), end=m.end())
             for m in IDENT_RE.finditer(text)]
    nums.sort(key=lambda n: n.start)
    _spread_ranges(text, nums)
    return nums


def unsupported(bullet: str, sources: str | list[str]) -> list[str]:
    """The numbers in `bullet` that no source supports, as written in the bullet."""
    if isinstance(sources, str):
        sources = [sources]
    pool = [n for source in sources for n in extract_numbers(source)]
    return [n.text for n in extract_numbers(bullet) if not any(_supports(s, n) for s in pool)]


def _supports(source: Num, claim: Num) -> bool:
    return (source.value == claim.value and source.unit == claim.unit
            and (claim.approx or not source.approx)   # may add "~", may not drop it
            and (source.plus or not claim.plus))      # may drop "+", may not add it


def _from_match(m: re.Match) -> Num:
    raw = m.group("num")
    base = Decimal(WORDS[raw.lower()]) if raw[0].isalpha() else Decimal(raw.replace(",", ""))
    scale_word = (m.group("scale1") or m.group("scale2") or "").lower()
    scale = SCALES.get(scale_word, 1)
    unit = _unit(m.group("unit")) if m.group("unit") else ""
    if not unit and m.group("cur"):
        unit = CURRENCIES[m.group("cur").lower()]
    return Num(m.group().strip(), base * scale, unit, approx=bool(m.group("approx")),
               plus=bool(m.group("plus1") or m.group("plus2")), scale=scale,
               start=m.start(), end=m.end())


def _unit(written: str) -> str:
    for pattern, unit in UNITS:
        if re.fullmatch(pattern, written):
            return unit
    return written


def _spread_ranges(text: str, nums: list[Num]) -> None:
    """In "77-98%", "Rs 5-10K" or "~2 to 3 hrs", share unit, scale, currency and "~" across both ends."""
    for low, high in zip(nums, nums[1:]):
        if low.value is None or high.value is None:
            continue
        if not RANGE_GAP_RE.fullmatch(text[low.end:high.start]):
            continue
        if high.scale != 1 and low.scale == 1:
            low.value *= high.scale
            low.scale = high.scale
        if not low.unit and high.unit:
            low.unit = high.unit
            low.text += high.unit if high.unit in ("%", "x") else " " + high.unit
        elif low.unit and not high.unit:
            high.unit = low.unit
        if low.approx:
            high.approx = True
