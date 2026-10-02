"""Plain data types shared across the agent."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

# India has no daylight saving, so a fixed offset avoids needing the tz database on Windows.
IST = timezone(timedelta(hours=5, minutes=30), name="IST")


@dataclass
class Job:
    """One role as listed on the placement portal.

    `pay`, `location` and `deadline` come from the portal's own fields, never from
    the LLM, so the notification can't show an invented number.
    """

    id: str
    company: str
    role: str
    pay: str = ""
    location: str = ""
    deadline: datetime | None = None  # timezone-aware
    eligible: bool = False
    is_open: bool = True
    jd_text: str = ""
    url: str = ""
    extra: dict = field(default_factory=dict)  # other portal fields, shown as-is


@dataclass
class Point:
    """One master CV fact in the points bank.

    `status` is draft | sent | verified | refuted (see `points.py`). Only a
    `verified` point may feed a CV. `note` is the coordinator's latest remark.
    """

    id: str
    section: str  # e.g. "Work experience", "Projects", "Positions of responsibility"
    text: str
    proof: str = ""  # where the evidence is, e.g. "Internship certificate"
    status: str = "draft"
    note: str = ""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def to_iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).isoformat() if dt else None


def from_iso(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None
