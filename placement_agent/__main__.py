"""Command line entry point.

    python -m placement_agent check --fixture fixtures/sample_jobs.json   one portal check
    python -m placement_agent bot   --fixture fixtures/sample_jobs.json   listen for button presses, check on a timer
                                    [--points fixtures/sample_points.json] (Apply then sends tailored CV bullets)
    python -m placement_agent preview --fixture fixtures/sample_jobs.json print the cards, send nothing
    python -m placement_agent tailor --jd fixtures/sample_jd.txt --points fixtures/sample_points.json
                                                                          print CV bullets tailored to a JD
    python -m placement_agent verify --points fixtures/sample_points.json print the verification request
                                                                          /verify would draft; sends nothing
    python -m placement_agent doctor --points data/points.json            check the setup; sends nothing
                                                                          unless --send-test
"""

import argparse
import logging
import os
import time
from pathlib import Path

from . import agent, cards, doctor, points, tailor, verify
from .llm import ask_claude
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


def run_tailor(args) -> None:
    if not args.jd:
        raise SystemExit("tailor needs --jd <file with the job description>.")
    if not args.points and not args.db:
        raise SystemExit("tailor needs --points <file>, or --db with a points bank in it.")
    store = Store(args.db or ":memory:")
    if args.points:
        points.import_points(store, points.load_points_file(args.points), utcnow())
    jd_text = Path(args.jd).read_text(encoding="utf-8")
    result = tailor.tailor(jd_text, store.list_points(), None if args.no_llm else ask_claude, args.count)
    print(tailor.format_result(result))


def run_verify_preview(args) -> None:
    """Print the verification request /verify would draft. Records and sends nothing."""
    if not args.points and not args.db:
        raise SystemExit("verify needs --points <file>, or --db with a points bank in it.")
    store = Store(args.db or ":memory:")
    if args.points:
        points.import_points(store, points.load_points_file(args.points), utcnow())
    ready, no_proof = verify.ready_points(store)
    if ready:
        print(verify.request_text(ready[:verify.MAX_POINTS], os.environ.get("STUDENT_NAME", "___")))
    else:
        print("No draft points with a proof reference to verify.")
    if no_proof:
        print("\nHeld back, no proof reference:", ", ".join(p.id for p in no_proof))
    waiting = store.list_points("sent")
    if waiting:
        print("Already waiting on a coordinator:", ", ".join(p.id for p in waiting))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="placement_agent")
    parser.add_argument("command", choices=["check", "bot", "preview", "tailor", "verify", "doctor"])
    parser.add_argument("--fixture", help="read jobs from a JSON file instead of the live portal")
    parser.add_argument("--db", help="SQLite file (default data/agent.db; tailor uses a throwaway"
                                     " in-memory bank unless --db is given)")
    parser.add_argument("--no-llm", action="store_true",
                        help="no LLM: JD opening as the card summary; verified wording as CV bullets")
    parser.add_argument("--every", type=int, default=30, help="minutes between portal checks in bot mode")
    parser.add_argument("--jd", help="tailor: text file with the job description")
    parser.add_argument("--points", help="tailor, verify, bot, doctor: JSON file of CV points")
    parser.add_argument("--send-test", action="store_true", help="doctor: also send one test message")
    parser.add_argument("--count", type=int, default=tailor.DEFAULT_COUNT,
                        help="tailor, bot: number of CV bullets per role")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    load_env(ROOT / ".env")

    if args.command == "tailor":
        run_tailor(args)
        return
    if args.command == "verify":
        run_verify_preview(args)
        return
    if args.command == "doctor":
        checks = doctor.run(os.environ, ROOT / ".env", Telegram, None if args.no_llm else ask_claude,
                            Path(args.points) if args.points else None, ROOT, args.send_test)
        print(doctor.report(checks))
        raise SystemExit(1 if any(c.status == "fail" for c in checks) else 0)

    args.db = args.db or str(ROOT / "data" / "agent.db")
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

    llm = None if args.no_llm else ask_claude
    student_name = os.environ.get("STUDENT_NAME", "___")

    def tailor_fn(jd_text, bank):
        return tailor.tailor(jd_text, bank, llm, args.count)

    logger.info("Bot running. Checking the portal every %d min. Ctrl+C to stop.", args.every)
    offset = int(store.get_meta("tg_offset") or 0) or None
    next_check = 0.0
    while True:
        if time.monotonic() >= next_check:
            if args.points:  # re-read each cycle, so edits to the file (e.g. corrections) are picked up
                try:
                    logger.info("Points bank: %s",
                                points.import_points(store, points.load_points_file(args.points), utcnow()))
                except (OSError, ValueError):
                    logger.exception("Could not load the points file")
            try:
                logger.info("Sent: %s", agent.check_portal(reader, store, tg, brief_fn, utcnow()))
            except Exception:  # keep the bot alive if one portal check fails
                logger.exception("Portal check failed")
            next_check = time.monotonic() + args.every * 60
        for update in tg.get_updates(offset=offset):
            offset = update["update_id"] + 1
            store.set_meta("tg_offset", str(offset))
            try:
                agent.handle_update(update, store, tg, utcnow(), tailor_fn, student_name)
            except Exception:
                logger.exception("Could not handle update %s", update.get("update_id"))


if __name__ == "__main__":
    main()
