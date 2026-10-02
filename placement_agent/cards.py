"""Builds the Telegram job card, its buttons, and the tailored-bullets message."""

from datetime import datetime
from html import escape

from .models import IST, Job
from .tailor import TailorResult, report_lines
from .telegram import keyboard

# Callback data is "<action>:<job_id>[:<arg>]". Telegram caps it at 64 bytes.
APPLY, IGNORE, LATER, REMIND, CHANGE = "a", "i", "l", "r", "c"

REMIND_OPTIONS = [("In 3 hours", "3h"), ("Tonight 9 PM", "eve"), ("Tomorrow 9 AM", "morn")]


def time_left(deadline: datetime, now: datetime) -> str:
    seconds = (deadline - now).total_seconds()
    if seconds <= 0:
        return "closed"
    hours = int(seconds // 3600)
    if hours >= 48:
        return f"in {hours // 24} days"
    if hours >= 24:
        return f"in 1 day {hours - 24}h"
    if hours >= 1:
        return f"in {hours}h"
    return f"in {int(seconds // 60)} min"


def job_card(job: Job, brief: str, now: datetime, heading: str = "🆕 New role you can apply to",
             status: str = "") -> str:
    lines = [f"<b>{escape(heading)}</b>", "",
             f"🏢 <b>{escape(job.company)}</b>",
             f"💼 {escape(job.role)}",
             f"💰 Pay: {escape(job.pay) if job.pay else 'Not stated on the portal'}"]
    if job.location:
        lines.append(f"📍 {escape(job.location)}")
    if job.deadline:
        when = job.deadline.astimezone(IST).strftime("%a %d %b, %I:%M %p")
        lines.append(f"⏳ Apply by: {when} ({time_left(job.deadline, now)})")
    else:
        lines.append("⏳ Apply by: no deadline shown")
    for label, value in job.extra.items():
        lines.append(f"• {escape(str(label))}: {escape(str(value))}")
    if brief:
        lines += ["", "<b>JD in brief</b>", escape(brief)]
    if job.url:
        lines += ["", f'<a href="{escape(job.url, quote=True)}">Open on the portal</a>']
    if status:
        lines += ["", f"<b>{escape(status)}</b>"]
    return "\n".join(lines)


def bullets_card(job: Job, result: TailorResult) -> str:
    """Tailored CV bullets for one role, with how each was made. A draft for review, nothing more."""
    lines = [f"<b>📝 CV bullets for {escape(job.role)} at {escape(job.company)}</b>",
             "<i>Draft for your review. Nothing has been submitted.</i>", ""]
    if result.bullets:
        lines += [f"{i}. [{escape(b.point.section)}] {escape(b.text)}" for i, b in enumerate(result.bullets, 1)]
    else:
        lines.append("No bullets: there are no verified points to tailor from.")
    lines += ["", "<b>How they were made</b>"] + [escape(line) for line in report_lines(result)]
    return "\n".join(lines)


def notice_card(job: Job, text: str) -> str:
    return f"<b>📝 CV bullets for {escape(job.role)} at {escape(job.company)}</b>\n\n{escape(text)}"


def choice_buttons(job_id: str) -> dict:
    return keyboard([[("✅ Apply", f"{APPLY}:{job_id}"), ("🚫 Ignore", f"{IGNORE}:{job_id}")],
                     [("⏰ Remind me later", f"{LATER}:{job_id}")]])


def remind_buttons(job_id: str) -> dict:
    return keyboard([[(label, f"{REMIND}:{job_id}:{code}") for label, code in REMIND_OPTIONS],
                     [("« Back", f"{CHANGE}:{job_id}")]])


def change_button(job_id: str) -> dict:
    return keyboard([[("Change my answer", f"{CHANGE}:{job_id}")]])
