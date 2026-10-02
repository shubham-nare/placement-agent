"""Where jobs come from.

Anything with a `fetch_jobs() -> list[Job]` method works as a reader. The fixture
reader lets the rest of the agent be built and tested before the real portal
reader exists.
"""

import json
from datetime import datetime
from pathlib import Path

from .models import IST, Job


class FixtureReader:
    """Reads jobs from a JSON file shaped like `fixtures/sample_jobs.json`."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def fetch_jobs(self) -> list[Job]:
        jobs = []
        for item in json.loads(self.path.read_text(encoding="utf-8")):
            deadline = item.get("deadline")
            if deadline:
                deadline = datetime.fromisoformat(deadline)
                if deadline.tzinfo is None:
                    deadline = deadline.replace(tzinfo=IST)
            jobs.append(Job(id=str(item["id"]), company=item["company"], role=item["role"],
                            pay=item.get("pay", ""), location=item.get("location", ""),
                            deadline=deadline, eligible=bool(item.get("eligible", False)),
                            is_open=bool(item.get("is_open", True)), jd_text=item.get("jd_text", ""),
                            url=item.get("url", ""), extra=item.get("extra", {})))
        return jobs


class PortalReader:
    """Reads the live IITH placement portal. Not built yet: the page structure has to be mapped first."""

    def fetch_jobs(self) -> list[Job]:
        raise NotImplementedError("The live portal reader has not been built yet. Use --fixture for now.")
