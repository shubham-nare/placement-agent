"""The agent's two loops: check the portal and notify, and react to button presses.

Stage 1 is read-only towards the portal. Pressing "Apply" records the intent and,
if a tailoring function is given, sends CV bullets tailored to the JD for review
(see `bullets.py`). It does not submit an application.
"""

import logging
from datetime import datetime, timedelta

from . import bullets, cards, verify
from .bullets import TailorFn
from .models import IST, Job
from .store import Store

logger = logging.getLogger(__name__)

NUDGE_HOURS = 6            # last-call reminder for roles with no final answer
REMIND_BUFFER = timedelta(hours=2)  # a reminder must land at least this long before the deadline


def check_portal(reader, store: Store, tg, summarize, now: datetime) -> dict:
    """One cycle: read the portal, notify new eligible roles, send due reminders and last calls,
    and flag accepted CV bullets that went stale."""
    jobs = reader.fetch_jobs()
    for job in jobs:
        store.upsert_job(job, now)
    store.mark_missing_closed({job.id for job in jobs})

    sent = {"new": 0, "reminders": 0, "nudges": 0, "stale": 0}
    for job in store.jobs_to_notify():
        if job.deadline and job.deadline <= now:
            continue
        brief = _brief(store, job, summarize)
        if tg.send_message(cards.job_card(job, brief, now), cards.choice_buttons(job.id)):
            store.mark_notified(job.id, now)
            store.log(now, job.id, "notified")
            sent["new"] += 1

    for job in store.due_reminders(now):
        text = cards.job_card(job, store.get_brief(job.id), now, heading="⏰ Reminder: you asked me to check back")
        if tg.send_message(text, cards.choice_buttons(job.id)):
            store.clear_reminder(job.id)
            store.log(now, job.id, "reminded")
            sent["reminders"] += 1

    for job in store.jobs_to_nudge(now, NUDGE_HOURS):
        text = cards.job_card(job, store.get_brief(job.id), now, heading="⚠️ Closing soon and still undecided")
        if tg.send_message(text, cards.choice_buttons(job.id)):
            store.mark_nudged(job.id, now)
            store.clear_reminder(job.id)
            store.log(now, job.id, "nudged")
            sent["nudges"] += 1

    sent["stale"] = bullets.alert_stale(store, tg, now)
    return sent


def _brief(store: Store, job: Job, summarize) -> str:
    brief = store.get_brief(job.id)
    if not brief and job.jd_text:
        brief = summarize(job.jd_text)
        store.set_brief(job.id, brief)
    return brief


def remind_time(code: str, now: datetime) -> datetime:
    local = now.astimezone(IST)
    if code == "3h":
        return now + timedelta(hours=3)
    if code == "eve":
        target = local.replace(hour=21, minute=0, second=0, microsecond=0)
        return target if target > local else target + timedelta(days=1)
    if code == "morn":
        return (local + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
    raise ValueError(f"unknown remind option: {code}")


def handle_update(update: dict, store: Store, tg, now: datetime, tailor_fn: TailorFn | None = None,
                  student_name: str = "___") -> None:
    """React to one Telegram update. Only messages and button presses from the owner's chat count.

    `tailor_fn(jd_text, points)` drafts CV bullets after "Apply"; without it, Apply only records the intent.
    Typed messages are commands (/verify, /points, ...) or a coordinator's note; see `verify.py`.
    """
    typed = update.get("message")
    if typed:
        if str((typed.get("chat") or {}).get("id")) != tg.chat_id:
            logger.warning("Ignoring a message from another chat")
        elif typed.get("text"):
            verify.handle_text(typed["text"], store, tg, now, student_name)
        return
    cq = update.get("callback_query")
    if not cq:
        return
    message = cq.get("message") or {}
    if str((message.get("chat") or {}).get("id")) != tg.chat_id:
        logger.warning("Ignoring a button press from another chat")
        return

    action, _, rest = (cq.get("data") or "").partition(":")
    if action in verify.ACTIONS:
        if message.get("message_id") is not None:
            verify.handle_callback(action, rest, cq, store, tg, now)
        return
    if action in bullets.ACTIONS:
        if message.get("message_id") is not None:
            bullets.handle_callback(action, rest, cq, store, tg, now, tailor_fn)
        return
    job_id, _, arg = rest.partition(":")
    job = store.get_job(job_id)
    message_id = message.get("message_id")
    if not job or message_id is None:
        tg.answer_callback(cq["id"], "I no longer have this role on record.")
        return
    brief = store.get_brief(job_id)

    def show(status: str, buttons: dict, toast: str = "") -> None:
        tg.edit_message(message_id, cards.job_card(job, brief, now, heading="Role", status=status), buttons)
        tg.answer_callback(cq["id"], toast)

    closed = not job.is_open or (job.deadline is not None and job.deadline <= now)
    if closed and action != cards.IGNORE:
        show("Applications for this role have closed.", {"inline_keyboard": []}, "This role has closed.")
        return

    if action == cards.APPLY:
        store.set_decision(job_id, "apply", now)
        show("✅ Marked to apply. Nothing has been submitted yet.", cards.change_button(job_id), "Marked to apply")
        if tailor_fn:
            bullets.on_apply(job, store, tg, tailor_fn, now)
    elif action == cards.IGNORE:
        store.set_decision(job_id, "ignore", now)
        show("🚫 Ignored. I won't remind you about this one.", cards.change_button(job_id), "Ignored")
    elif action == cards.LATER:
        show("When should I remind you?", cards.remind_buttons(job_id))
    elif action == cards.REMIND:
        when = remind_time(arg, now)
        if job.deadline and when > job.deadline - REMIND_BUFFER:
            when = job.deadline - REMIND_BUFFER
        if when <= now:
            show("This role closes too soon for a reminder. Please decide now.",
                 cards.choice_buttons(job_id), "Closes too soon")
            return
        store.set_decision(job_id, "later", now, remind_at=when)
        local = when.astimezone(IST).strftime("%a %d %b, %I:%M %p")
        show(f"⏰ I'll remind you on {local}.", cards.change_button(job_id), "Reminder set")
    elif action == cards.CHANGE:
        store.clear_decision(job_id, now)
        show("", cards.choice_buttons(job_id))
    else:
        tg.answer_callback(cq["id"])

