"""SQLite state: which jobs we've seen, what was sent, and what the user decided.

Every notification and button press is also written to `events`, so usage numbers
(jobs screened, time to decision) can be reported from real data later.
"""

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from .models import Job, Point, from_iso, to_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    company TEXT NOT NULL,
    role TEXT NOT NULL,
    pay TEXT, location TEXT, deadline TEXT,
    eligible INTEGER NOT NULL, is_open INTEGER NOT NULL,
    jd_text TEXT, jd_brief TEXT, url TEXT, extra TEXT,
    first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
    notified_at TEXT, nudged_at TEXT
);
CREATE TABLE IF NOT EXISTS decisions (
    job_id TEXT PRIMARY KEY REFERENCES jobs(id),
    decision TEXT NOT NULL,          -- apply | ignore | later
    decided_at TEXT NOT NULL,
    remind_at TEXT                   -- only for 'later'
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL, job_id TEXT, type TEXT NOT NULL, detail TEXT
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS points (
    id TEXT PRIMARY KEY,
    section TEXT NOT NULL,
    text TEXT NOT NULL,
    proof TEXT,
    status TEXT NOT NULL,            -- draft | sent | verified | refuted
    note TEXT,                       -- coordinator's note on the latest verdict
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bullet_sets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL REFERENCES jobs(id),
    created_at TEXT NOT NULL,
    accepted_at TEXT,
    status TEXT NOT NULL,            -- proposed | accepted | replaced
    bullets TEXT NOT NULL,           -- JSON: [{point, section, text, reworded, source, how}]
    notes TEXT NOT NULL              -- JSON: tailoring notes
);
CREATE TABLE IF NOT EXISTS verify_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    closed_at TEXT,
    outcome TEXT,                    -- sent | dismissed
    points TEXT NOT NULL             -- JSON: the points exactly as shown in the request
);
"""


class Store:
    def __init__(self, path: str | Path = ":memory:"):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path))
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    # --- jobs -----------------------------------------------------------------

    def upsert_job(self, job: Job, now: datetime) -> bool:
        """Insert or refresh a job. Returns True if it was not seen before."""
        is_new = self.db.execute("SELECT 1 FROM jobs WHERE id = ?", (job.id,)).fetchone() is None
        fields = (job.company, job.role, job.pay, job.location, to_iso(job.deadline),
                  int(job.eligible), int(job.is_open), job.jd_text, job.url, json.dumps(job.extra))
        if is_new:
            self.db.execute(
                "INSERT INTO jobs (id, company, role, pay, location, deadline, eligible, is_open,"
                " jd_text, url, extra, first_seen, last_seen) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (job.id, *fields, to_iso(now), to_iso(now)))
            self.log(now, job.id, "seen")
        else:
            self.db.execute(
                "UPDATE jobs SET company=?, role=?, pay=?, location=?, deadline=?, eligible=?,"
                " is_open=?, jd_text=?, url=?, extra=?, last_seen=? WHERE id=?",
                (*fields, to_iso(now), job.id))
        self.db.commit()
        return is_new

    def mark_missing_closed(self, seen_ids: set[str]) -> None:
        """A job that drops off the portal's open list is treated as closed."""
        open_ids = {r["id"] for r in self.db.execute("SELECT id FROM jobs WHERE is_open = 1")}
        for job_id in open_ids - seen_ids:
            self.db.execute("UPDATE jobs SET is_open = 0 WHERE id = ?", (job_id,))
        self.db.commit()

    def get_job(self, job_id: str) -> Job | None:
        row = self.db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._job(row) if row else None

    def get_brief(self, job_id: str) -> str:
        row = self.db.execute("SELECT jd_brief FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return (row["jd_brief"] or "") if row else ""

    def set_brief(self, job_id: str, brief: str) -> None:
        self.db.execute("UPDATE jobs SET jd_brief = ? WHERE id = ?", (brief, job_id))
        self.db.commit()

    def jobs_to_notify(self) -> list[Job]:
        rows = self.db.execute(
            "SELECT * FROM jobs WHERE eligible = 1 AND is_open = 1 AND notified_at IS NULL"
            " ORDER BY deadline IS NULL, deadline")
        return [self._job(r) for r in rows]

    def mark_notified(self, job_id: str, now: datetime) -> None:
        self.db.execute("UPDATE jobs SET notified_at = ? WHERE id = ?", (to_iso(now), job_id))
        self.db.commit()

    def jobs_to_nudge(self, now: datetime, within_hours: float) -> list[Job]:
        """Open, already-notified jobs closing soon that still have no final answer."""
        rows = self.db.execute(
            "SELECT j.* FROM jobs j LEFT JOIN decisions d ON d.job_id = j.id"
            " WHERE j.eligible = 1 AND j.is_open = 1 AND j.notified_at IS NOT NULL"
            " AND j.nudged_at IS NULL AND j.deadline IS NOT NULL"
            " AND (d.decision IS NULL OR d.decision = 'later')")
        due = []
        for row in rows:
            hours_left = (from_iso(row["deadline"]) - now).total_seconds() / 3600
            if 0 < hours_left <= within_hours:
                due.append(self._job(row))
        return due

    def mark_nudged(self, job_id: str, now: datetime) -> None:
        self.db.execute("UPDATE jobs SET nudged_at = ? WHERE id = ?", (to_iso(now), job_id))
        self.db.commit()

    # --- decisions ------------------------------------------------------------

    def set_decision(self, job_id: str, decision: str, now: datetime,
                     remind_at: datetime | None = None) -> None:
        self.db.execute(
            "INSERT INTO decisions (job_id, decision, decided_at, remind_at) VALUES (?,?,?,?)"
            " ON CONFLICT(job_id) DO UPDATE SET decision=excluded.decision,"
            " decided_at=excluded.decided_at, remind_at=excluded.remind_at",
            (job_id, decision, to_iso(now), to_iso(remind_at)))
        self.log(now, job_id, f"decision:{decision}", to_iso(remind_at))
        self.db.commit()

    def clear_decision(self, job_id: str, now: datetime) -> None:
        self.db.execute("DELETE FROM decisions WHERE job_id = ?", (job_id,))
        self.log(now, job_id, "decision:cleared")
        self.db.commit()

    def get_decision(self, job_id: str) -> tuple[str, datetime | None] | None:
        row = self.db.execute(
            "SELECT decision, remind_at FROM decisions WHERE job_id = ?", (job_id,)).fetchone()
        return (row["decision"], from_iso(row["remind_at"])) if row else None

    def due_reminders(self, now: datetime) -> list[Job]:
        rows = self.db.execute(
            "SELECT j.* FROM jobs j JOIN decisions d ON d.job_id = j.id"
            " WHERE d.decision = 'later' AND d.remind_at IS NOT NULL AND d.remind_at <= ?"
            " AND j.is_open = 1", (to_iso(now),))
        return [self._job(r) for r in rows]

    def clear_reminder(self, job_id: str) -> None:
        self.db.execute("UPDATE decisions SET remind_at = NULL WHERE job_id = ?", (job_id,))
        self.db.commit()

    # --- points bank ----------------------------------------------------------
    # Status rules live in points.py; these methods only read and write rows.

    def get_point(self, point_id: str) -> Point | None:
        row = self.db.execute("SELECT * FROM points WHERE id = ?", (point_id,)).fetchone()
        return self._point(row) if row else None

    def list_points(self, status: str | None = None) -> list[Point]:
        if status:
            rows = self.db.execute("SELECT * FROM points WHERE status = ? ORDER BY rowid", (status,))
        else:
            rows = self.db.execute("SELECT * FROM points ORDER BY rowid")
        return [self._point(r) for r in rows]

    def save_point(self, point: Point, now: datetime) -> None:
        self.db.execute(
            "INSERT INTO points (id, section, text, proof, status, note, updated_at) VALUES (?,?,?,?,?,?,?)"
            " ON CONFLICT(id) DO UPDATE SET section=excluded.section, text=excluded.text,"
            " proof=excluded.proof, status=excluded.status, note=excluded.note,"
            " updated_at=excluded.updated_at",
            (point.id, point.section, point.text, point.proof, point.status, point.note, to_iso(now)))
        self.db.commit()

    def point_events(self, point_id: str) -> list[sqlite3.Row]:
        """Events about one point. They carry no job, so the point id sits in `detail`."""
        rows = self.db.execute("SELECT * FROM events WHERE type LIKE 'point:%' ORDER BY id")
        return [r for r in rows if json.loads(r["detail"] or "{}").get("point") == point_id]

    # --- tailored bullet sets --------------------------------------------------
    # One row per tailoring run for a job. Rules live in bullets.py.

    def create_bullet_set(self, job_id: str, bullets: list[dict], notes: list[str], now: datetime) -> int:
        """Add a proposed set; any older proposed set for the job is replaced by it."""
        self.db.execute("UPDATE bullet_sets SET status = 'replaced' WHERE job_id = ? AND status = 'proposed'",
                        (job_id,))
        cur = self.db.execute(
            "INSERT INTO bullet_sets (job_id, created_at, status, bullets, notes) VALUES (?,?,?,?,?)",
            (job_id, to_iso(now), "proposed", json.dumps(bullets), json.dumps(notes)))
        self.db.commit()
        return cur.lastrowid

    def get_bullet_set(self, set_id: int) -> dict | None:
        row = self.db.execute("SELECT * FROM bullet_sets WHERE id = ?", (set_id,)).fetchone()
        return self._bullet_set(row) if row else None

    def accepted_bullet_set(self, job_id: str) -> dict | None:
        row = self.db.execute("SELECT * FROM bullet_sets WHERE job_id = ? AND status = 'accepted'"
                              " ORDER BY id DESC LIMIT 1", (job_id,)).fetchone()
        return self._bullet_set(row) if row else None

    def accepted_bullet_sets(self) -> list[dict]:
        rows = self.db.execute("SELECT * FROM bullet_sets WHERE status = 'accepted' ORDER BY id")
        return [self._bullet_set(r) for r in rows]

    def set_bullets(self, set_id: int, bullets: list[dict]) -> None:
        self.db.execute("UPDATE bullet_sets SET bullets = ? WHERE id = ?", (json.dumps(bullets), set_id))
        self.db.commit()

    def accept_bullet_set(self, set_id: int, now: datetime) -> None:
        """Mark a set accepted; the job's previously accepted set, if any, is replaced."""
        job_id = self.db.execute("SELECT job_id FROM bullet_sets WHERE id = ?", (set_id,)).fetchone()["job_id"]
        self.db.execute("UPDATE bullet_sets SET status = 'replaced' WHERE job_id = ? AND status = 'accepted'",
                        (job_id,))
        self.db.execute("UPDATE bullet_sets SET status = 'accepted', accepted_at = ? WHERE id = ?",
                        (to_iso(now), set_id))
        self.db.commit()

    def replace_bullet_set(self, set_id: int) -> None:
        self.db.execute("UPDATE bullet_sets SET status = 'replaced' WHERE id = ?", (set_id,))
        self.db.commit()

    # --- verification requests -----------------------------------------------

    def create_verify_request(self, snapshot: list[dict], now: datetime) -> int:
        cur = self.db.execute("INSERT INTO verify_requests (created_at, points) VALUES (?, ?)",
                              (to_iso(now), json.dumps(snapshot)))
        self.db.commit()
        return cur.lastrowid

    def get_verify_request(self, request_id: int) -> dict | None:
        row = self.db.execute("SELECT * FROM verify_requests WHERE id = ?", (request_id,)).fetchone()
        if not row:
            return None
        return {"id": row["id"], "created_at": from_iso(row["created_at"]), "outcome": row["outcome"],
                "closed_at": from_iso(row["closed_at"]), "points": json.loads(row["points"])}

    def close_verify_request(self, request_id: int, outcome: str, now: datetime) -> None:
        self.db.execute("UPDATE verify_requests SET outcome = ?, closed_at = ? WHERE id = ?",
                        (outcome, to_iso(now), request_id))
        self.db.commit()

    # --- misc -----------------------------------------------------------------

    def log(self, now: datetime, job_id: str | None, type_: str, detail: str | None = None) -> None:
        self.db.execute("INSERT INTO events (ts, job_id, type, detail) VALUES (?,?,?,?)",
                        (to_iso(now), job_id, type_, detail))
        self.db.commit()

    def events(self, job_id: str | None = None) -> list[sqlite3.Row]:
        if job_id:
            return list(self.db.execute("SELECT * FROM events WHERE job_id = ? ORDER BY id", (job_id,)))
        return list(self.db.execute("SELECT * FROM events ORDER BY id"))

    def get_meta(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self.db.execute("INSERT INTO meta (key, value) VALUES (?,?)"
                        " ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
        self.db.commit()

    @staticmethod
    def _bullet_set(row: sqlite3.Row) -> dict:
        return {"id": row["id"], "job_id": row["job_id"], "status": row["status"],
                "created_at": from_iso(row["created_at"]), "accepted_at": from_iso(row["accepted_at"]),
                "bullets": json.loads(row["bullets"]), "notes": json.loads(row["notes"])}

    @staticmethod
    def _point(row: sqlite3.Row) -> Point:
        return Point(id=row["id"], section=row["section"], text=row["text"], proof=row["proof"] or "",
                     status=row["status"], note=row["note"] or "")

    @staticmethod
    def _job(row: sqlite3.Row) -> Job:
        return Job(id=row["id"], company=row["company"], role=row["role"], pay=row["pay"] or "",
                   location=row["location"] or "", deadline=from_iso(row["deadline"]),
                   eligible=bool(row["eligible"]), is_open=bool(row["is_open"]),
                   jd_text=row["jd_text"] or "", url=row["url"] or "",
                   extra=json.loads(row["extra"] or "{}"))
