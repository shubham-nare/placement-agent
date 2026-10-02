"""Tailors CV bullets to a JD from the verified-points bank.

The LLM picks the points most relevant to the JD and rewords each into one line of at most
124 characters, Context -> Action -> Result. Every draft goes through the fact check (numbers,
then names and claims) and the length limit. A failing draft gets one retry; if that fails too, the bullet falls back to the
point's verified text. Only `verified` points are ever offered to the LLM or shipped.

If the LLM is unavailable or its answer cannot be read, the points are ranked by word overlap
with the JD and shipped in their verified wording.
"""

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Callable

from .factcheck import unsupported, unsupported_claims
from .llm import LLMError
from .models import Point

logger = logging.getLogger(__name__)

MAX_CHARS = 124
DEFAULT_COUNT = 5
JD_LIMIT = 12000

PICK_PROMPT = """You are tailoring a student's CV to a job description.

Below are the student's verified CV points, each with an id. Pick the {count} points most relevant to the job, most relevant first, and rewrite each one as a single CV line.

Rules for each line:
- At most {max_chars} characters. Context -> Action -> Result. Start with a strong past-tense verb.
- Use only facts stated in that one point. Keep every number exactly as written, with its unit and any "~" or "+". You may leave a number out. Never add, change or round a number.
- Do not add tools, names, results or claims the point does not state. Do not upgrade the student's role
  (e.g. "helped" to "led"), add sole credit, awards or superlatives, or flip a direction ("increased"/"reduced").
- Plain text, no markdown.

Reply with JSON only, no commentary: [{{"id": "<point id>", "bullet": "<line>"}}, ...]

JOB DESCRIPTION:
{jd}

VERIFIED POINTS:
{points}
"""

RETRY_PROMPT = """Rewrite this CV line. The previous draft was rejected: {reason}.

Rules:
- At most {max_chars} characters. Context -> Action -> Result. Start with a strong past-tense verb.
- Use only facts in the source point. Keep every number exactly as written, with its unit and any "~" or "+". You may leave a number out. Never add, change or round a number.
- Do not add tools, names or claims, and do not make the student's role sound bigger than the point says.
- Plain text, no markdown, no quotes.

Reply with the line only.

SOURCE POINT:
{source}

REJECTED DRAFT:
{draft}

JOB DESCRIPTION (for emphasis only):
{jd}
"""

STOPWORDS = set("""a an and are as at be by for from has have in is it of on or our the their this to
we will with you your who what when where which work working able using use used""".split())

LLM = Callable[[str], str]


@dataclass
class Bullet:
    point: Point
    text: str                      # what goes on the CV
    reworded: bool                 # False: the verified text, unchanged
    rejected: list[tuple[str, str]] = field(default_factory=list)  # (draft, why it failed)
    warning: str = ""


@dataclass
class TailorResult:
    bullets: list[Bullet]
    notes: list[str] = field(default_factory=list)


def check_draft(draft: str, point: Point) -> str:
    """Why a draft cannot ship, or "" if it can."""
    if not draft:
        return "empty draft"
    problems = []
    if len(draft) > MAX_CHARS:
        problems.append(f"{len(draft)} characters, over the {MAX_CHARS} limit")
    bad = unsupported(draft, point.text)
    if bad:
        problems.append("not in the verified point: " + ", ".join(bad))
    claims = unsupported_claims(draft, point.text)
    if claims:
        problems.append("names or claims not in the verified point: " + ", ".join(claims))
    return "; ".join(problems)


def tailor(jd_text: str, points: list[Point], llm: LLM | None, count: int = DEFAULT_COUNT) -> TailorResult:
    verified = [p for p in points if p.status == "verified"]
    notes = []
    skipped = len(points) - len(verified)
    if skipped:
        notes.append(f"{skipped} point(s) not verified yet, so not used.")
    if not verified:
        notes.append("No verified points to tailor from.")
        return TailorResult([], notes)

    picks = None
    if llm is None:
        notes.append("LLM not used: points ranked by word overlap with the JD, verified wording kept.")
    else:
        picks = _ask_for_picks(jd_text, verified, llm, count, notes)
    if picks is None:
        return TailorResult([Bullet(p, p.text, False, warning=_length_warning(p))
                             for p in rank_by_overlap(jd_text, verified)[:count]], notes)

    bullets = []
    for point, draft in picks[:count]:
        bullets.append(_settle(jd_text, point, draft, llm))
    return TailorResult(bullets, notes)


def rank_by_overlap(jd_text: str, points: list[Point]) -> list[Point]:
    jd_words = _words(jd_text)
    return sorted(points, key=lambda p: -len(_words(p.text) & jd_words))  # stable: file order breaks ties


def format_result(result: TailorResult) -> str:
    lines = [f"Tailored bullets ({len(result.bullets)}):"]
    for i, b in enumerate(result.bullets, 1):
        lines.append(f"{i:>2}. [{b.point.section}] {b.text}")
    lines += ["", "Report:"]
    lines += ["  " + line for line in report_lines(result)]
    return "\n".join(lines)


def report_lines(result: TailorResult) -> list[str]:
    """One line per bullet saying how it was made, then warnings and notes."""
    lines = [line for b in result.bullets for line in describe(b)]
    return lines + [f"Note: {note}" for note in result.notes]


def describe(b: Bullet) -> list[str]:
    """How one bullet was made, plus its warning if it has one."""
    if b.reworded:
        how = "reworded" + (f" on retry (first draft: {b.rejected[0][1]})" if b.rejected else "")
    elif b.rejected:
        how = "fell back to verified text; " + "; ".join(
            f"draft {i}: {why}" for i, (_, why) in enumerate(b.rejected, 1))
    else:
        how = "verified text"
    lines = [f"{b.point.id}: {how}"]
    if b.warning:
        lines.append(f"{b.point.id}: warning: {b.warning}")
    return lines


def _ask_for_picks(jd_text: str, verified: list[Point], llm: LLM, count: int,
                   notes: list[str]) -> list[tuple[Point, str]] | None:
    listing = "\n".join(f"[{p.id}] ({p.section}) {p.text}" for p in verified)
    prompt = PICK_PROMPT.format(count=min(count, len(verified)), max_chars=MAX_CHARS,
                                jd=jd_text[:JD_LIMIT], points=listing)
    try:
        items = _parse_json_list(llm(prompt))
    except (LLMError, ValueError) as exc:
        notes.append(f"LLM pick failed ({exc}): points ranked by word overlap with the JD, verified wording kept.")
        return None

    by_id = {p.id: p for p in verified}
    picks, seen = [], set()
    for item in items:
        point_id = str(item.get("id", "")) if isinstance(item, dict) else ""
        if point_id not in by_id:
            notes.append(f"LLM picked {point_id or 'a point with no id'}, which is not a verified point; ignored.")
            continue
        if point_id in seen:
            continue
        seen.add(point_id)
        picks.append((by_id[point_id], _clean(str(item.get("bullet", "")))))
    if not picks:
        notes.append("LLM picked no usable points: ranked by word overlap with the JD, verified wording kept.")
        return None
    return picks


def _settle(jd_text: str, point: Point, draft: str, llm: LLM) -> Bullet:
    """Check a draft, retry once if it fails, else fall back to the verified text."""
    rejected = []
    reason = check_draft(draft, point)
    if not reason:
        return Bullet(point, draft, draft != point.text)
    rejected.append((draft, reason))
    try:
        answer = llm(RETRY_PROMPT.format(reason=reason, max_chars=MAX_CHARS, source=point.text,
                                         draft=draft, jd=jd_text[:4000]))
    except LLMError as exc:
        rejected.append(("", f"retry failed: {exc}"))
    else:
        lines = [line for line in answer.splitlines() if line.strip()]
        retry = _clean(lines[0]) if lines else ""
        reason = check_draft(retry, point)
        if not reason:
            return Bullet(point, retry, retry != point.text, rejected)
        rejected.append((retry, reason))
    return Bullet(point, point.text, False, rejected, _length_warning(point))


def _length_warning(point: Point) -> str:
    if len(point.text) <= MAX_CHARS:
        return ""
    return (f"verified text is {len(point.text)} characters, over the {MAX_CHARS} limit;"
            " shorten the point and get it re-verified")


def _parse_json_list(answer: str) -> list:
    start, end = answer.find("["), answer.rfind("]")
    if start < 0 or end < start:
        raise ValueError("no JSON list in the answer")
    try:
        items = json.loads(answer[start:end + 1])
    except json.JSONDecodeError as exc:
        raise ValueError(f"unreadable JSON: {exc.msg}") from exc
    if not isinstance(items, list):
        raise ValueError("answer is not a JSON list")
    return items


def _clean(line: str) -> str:
    line = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", line.strip())
    return " ".join(line.strip().strip('"').split())


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z][a-z0-9+/#-]+", text.lower()) if w not in STOPWORDS and len(w) > 2}
