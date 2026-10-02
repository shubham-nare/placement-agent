"""The verified-points bank: the student's master CV facts and their verification status.

Each fact is verified once, with its proof, by a placement coordinator:

    draft -> sent -> verified
                  -> refuted (with the coordinator's note) -> draft (corrected) -> sent -> ...

Changing a point's text or proof sends it back to `draft` from any status, because
the new wording is a new claim. Only `verified` points may feed a CV.

Every status change is logged to `events` as `point:<new status>`, with the point id
in `detail`. Recording "sent" here does not send anything; the request itself will be
approval-gated on Telegram.
"""

import json
from datetime import datetime
from pathlib import Path

from .models import Point
from .store import Store

STATUSES = ("draft", "sent", "verified", "refuted")
# Moves made by a status update. Going back to draft is done by `revise`.
NEXT = {"draft": {"sent"}, "sent": {"verified", "refuted"}}
MAX_ID_BYTES = 40  # ids go into Telegram callback data, which is capped at 64 bytes


class TransitionError(ValueError):
    pass


def load_points_file(path: str | Path) -> list[Point]:
    """Read points from a JSON list shaped like `fixtures/sample_points.json`."""
    points, seen = [], set()
    items = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(items, list):
        raise ValueError("The points file must be a JSON list of points")
    for item in items:
        missing = [k for k in ("id", "section", "text") if not str(item.get(k, "")).strip()]
        if missing:
            raise ValueError(f"Point {item.get('id', '?')} is missing {', '.join(missing)}")
        if str(item["id"]) in seen:  # a repeated id would flip the point between two texts on every import
            raise ValueError(f"Point id {item['id']!r} appears more than once")
        seen.add(str(item["id"]))
        if len(str(item["id"]).encode()) > MAX_ID_BYTES:
            raise ValueError(f"Point id {item['id']!r} is longer than {MAX_ID_BYTES} bytes")
        status = item.get("status", "draft")
        if status not in STATUSES:
            raise ValueError(f"Point {item['id']} has unknown status {status!r}")
        points.append(Point(id=str(item["id"]), section=item["section"], text=item["text"].strip(),
                            proof=item.get("proof", ""), status=status, note=item.get("note", "")))
    return points


def import_points(store: Store, points: list[Point], now: datetime) -> dict:
    """Add new points with their stated status; refresh known ones.

    For a point already in the bank, the bank's status wins. If its text or proof
    differs from the file, it is revised and so goes back to draft.
    """
    counts = {"added": 0, "revised": 0, "unchanged": 0}
    for point in points:
        old = store.get_point(point.id)
        if old is None:
            store.save_point(point, now)
            _log(store, now, point.status, point.id, reason="imported")
            counts["added"] += 1
        elif (old.text, old.proof) != (point.text, point.proof):
            old.section = point.section
            revise(store, point.id, now, point.text, point.proof, _point=old)
            counts["revised"] += 1
        else:
            if old.section != point.section:
                old.section = point.section
                store.save_point(old, now)
            counts["unchanged"] += 1
    return counts


def mark_sent(store: Store, point_id: str, now: datetime) -> Point:
    return _move(store, point_id, "sent", now)


def mark_verified(store: Store, point_id: str, now: datetime, note: str = "") -> Point:
    return _move(store, point_id, "verified", now, note)


def mark_refuted(store: Store, point_id: str, now: datetime, note: str) -> Point:
    if not note.strip():
        raise ValueError("A refuted point needs the coordinator's note saying what is wrong")
    return _move(store, point_id, "refuted", now, note)


def revise(store: Store, point_id: str, now: datetime, text: str, proof: str | None = None,
           _point: Point | None = None) -> Point:
    """Correct a point's text (and optionally its proof). It goes back to draft for re-verification.

    The coordinator's last note is kept, so a refuted point shows what to fix until it is re-verified.
    """
    point = _point or _get(store, point_id)
    text = text.strip()
    proof = point.proof if proof is None else proof
    if (text, proof) == (point.text, point.proof) and point.status == "draft":
        return point
    status_from = point.status
    point.text, point.proof, point.status = text, proof, "draft"
    store.save_point(point, now)
    _log(store, now, "draft", point.id, prev=status_from, reason="revised")
    return point


def verified_points(store: Store) -> list[Point]:
    return store.list_points("verified")


def _move(store: Store, point_id: str, status: str, now: datetime, note: str | None = None) -> Point:
    point = _get(store, point_id)
    if status not in NEXT.get(point.status, set()):
        raise TransitionError(f"Point {point_id} is {point.status}; it cannot become {status}")
    status_from = point.status
    point.status = status
    if note is not None:
        point.note = note
    store.save_point(point, now)
    _log(store, now, status, point.id, prev=status_from, note=note)
    return point


def _get(store: Store, point_id: str) -> Point:
    point = store.get_point(point_id)
    if point is None:
        raise KeyError(f"No point with id {point_id}")
    return point


def _log(store: Store, now: datetime, status: str, point_id: str, prev: str | None = None,
         **extra) -> None:
    detail = {"point": point_id, "from": prev, **extra}
    detail = {k: v for k, v in detail.items() if v is not None}
    store.log(now, None, f"point:{status}", json.dumps(detail))
