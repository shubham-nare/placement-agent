"""Command line entry point.

    python -m placement_agent check --fixture fixtures/sample_jobs.json   one portal check
    python -m placement_agent bot   --fixture fixtures/sample_jobs.json   listen for button presses, check on a timer
    python -m placement_agent preview --fixture fixtures/sample_jobs.json print the cards, send nothing
"""

import argparse
import logging
import os
import time
from pathlib import Path

from . import agent, cards
from .models import utcnow
from .portal import FixtureReader, PortalReader
from .store import Store
from .summarize import fallback_brief, summarize
from .telegram import Telegram

ROOT = Path(__file__).resolve().parent.parent
logger = logging.getLogger("placement_agent")


def load_env(path: Path) -> None:
    """Minimal .env loader: KEY=value lines, existing environment wins."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def make_telegram() -> Telegram:
    token, chat_id = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        raise SystemExit("Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env first (see .env.example).")
    return Telegram(token, chat_id)


def main() -> None:
    parser = argparse.ArgumentParser(prog="placement_agent")
    parser.add_argument("command", choices=["check", "bot", "preview"])
    parser.add_argument("--fixture", help="read jobs from a JSON file instead of the live portal")
    parser.add_argument("--db", default=str(ROOT / "data" / "agent.db"))
    parser.add_argument("--no-llm", action="store_true", help="use the JD's opening instead of an LLM summary")
    parser.add_argument("--every", type=int, default=30, help="minutes between portal checks in bot mode")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    load_env(ROOT / ".env")
    reader = FixtureReader(args.fixture) if args.fixture else PortalReader()
    brief_fn = fallback_brief if args.no_llm else summarize

    if args.command == "preview":
        now = utcnow()
        for job in reader.fetch_jobs():
            if job.eligible and job.is_open:
                print(cards.job_card(job, brief_fn(job.jd_text), now), "\n" + "-" * 60)
        return

    store, tg = Store(args.db), make_telegram()
    if args.command == "check":
        logger.info("Sent: %s", agent.check_portal(reader, store, tg, brief_fn, utcnow()))
        return

    logger.info("Bot running. Checking the portal every %d min. Ctrl+C to stop.", args.every)
    offset = int(store.get_meta("tg_offset") or 0) or None
    next_check = 0.0
    while True:
        if time.monotonic() >= next_check:
            try:
                logger.info("Sent: %s", agent.check_portal(reader, store, tg, brief_fn, utcnow()))
            except Exception:  # keep the bot alive if one portal check fails
                logger.exception("Portal check failed")
            next_check = time.monotonic() + args.every * 60
        for update in tg.get_updates(offset=offset):
            offset = update["update_id"] + 1
            store.set_meta("tg_offset", str(offset))
            try:
                agent.handle_update(update, store, tg, utcnow())
            except Exception:
                logger.exception("Could not handle update %s", update.get("update_id"))


if __name__ == "__main__":
    main()
