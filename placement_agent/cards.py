"""Builds the Telegram messages and buttons: job cards, tailored bullets, verification requests."""

from datetime import datetime
from html import escape

from .models import IST, Job, Point
from .telegram import keyboard

# Callback data is "<action>:<job_id>[:<arg>]". Telegram caps it at 64 bytes.
APPLY, IGNORE, LATER, REMIND, CHANGE = "a", "i", "l", "r", "c"
# Verification callbacks are "<action>:<request_id>" and "<action>:<point_id>".
VERIFY_SENT, VERIFY_NOT_NOW, VERDICT_OK, VERDICT_BAD = "vs", "vn", "vv", "vx"
# Tailored-bullet callbacks are "<action>:<set_id>[:<bullet number>]".
BULLETS_ACCEPT, BULLETS_REDO, BULLETS_VERIFIED = "ba", "br", "bv"
BULLETS_DRAFT = "Draft for your review. Nothing has been submitted."
BULLETS_ACCEPTED = "✅ Accepted for this role. Nothing has been submitted."
BULLETS_REPLACED = "Replaced by a newer draft."
STALE_ALERT_HEADING = "<b>⚠️ Your accepted CV bullets for this role are out of date</b>\n\n"

HELP_TEXT = ("<b>Commands</b>\n"
             "/verify: draft a request to verify your draft CV points, and record verdicts\n"
             "/points: what is in your points bank\n"
             "/cancel: stop waiting for a coordinator's note")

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


def bullets_card(job: Job, bullets: list[dict], notes: list[str], subtitle: str,
                 footer: list[str] = ()) -> str:
    """Tailored CV bullets for one role, and how each was made."""
    lines = [f"<b>📝 CV bullets for {escape(job.role)} at {escape(job.company)}</b>",
             f"<i>{escape(subtitle)}</i>", ""]
    if bullets:
        lines += [f"{i}. [{escape(b['section'])}] {escape(b['text'])}" for i, b in enumerate(bullets, 1)]
    else:
        lines.append("No bullets: there are no verified points to tailor from.")
    lines += ["", "<b>How they were made</b>"]
    lines += [escape(line) for b in bullets for line in b["how"]]
    lines += [escape(f"Note: {note}") for note in notes]
    if footer:
        lines += [""] + [f"<b>{escape(line)}</b>" for line in footer]
    return "\n".join(lines)


def bullet_buttons(set_id: int, bullets: list[dict], can_accept: bool, can_edit: bool) -> dict:
    rows = [[("✅ Looks good", f"{BULLETS_ACCEPT}:{set_id}")] if can_accept else []]
    rows[0].append(("🔁 Redo", f"{BULLETS_REDO}:{set_id}"))
    if can_edit:
        swaps = [(f"#{i}: verified wording", f"{BULLETS_VERIFIED}:{set_id}:{i}")
                 for i, b in enumerate(bullets, 1) if b["reworded"]]
        rows += [swaps[i:i + 2] for i in range(0, len(swaps), 2)]
    return keyboard(rows)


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


# --- verification requests --------------------------------------------------------------------

def request_card(included: list[Point], no_proof: list[Point], request: str) -> str:
    lines = [f"<b>📨 Verification request ready ({len(included)} point{'s' if len(included) != 1 else ''})</b>",
             "Copy the text below and send it to your placement coordinator yourself. I don't send it.",
             "Press <b>I've sent it</b> once you have; that marks these points as sent.", "",
             f"<pre>{escape(request)}</pre>"]
    if no_proof:
        lines += ["", _no_proof_line(no_proof)]
    return "\n".join(lines)


def request_buttons(request_id: int) -> dict:
    return keyboard([[("📤 I've sent it", f"{VERIFY_SENT}:{request_id}"),
                      ("Not now", f"{VERIFY_NOT_NOW}:{request_id}")]])


def request_closed_card(status: str) -> str:
    return f"<b>📨 Verification request</b>\n\n{escape(status)}"


def sent_summary(marked: list[str], skipped: list[str], now: datetime) -> str:
    when = now.astimezone(IST).strftime("%a %d %b, %I:%M %p")
    lines = [f"Marked as sent on {when}: {', '.join(marked) if marked else 'none'}."]
    if skipped:
        lines.append(f"Not marked, because they changed or were already sent after this request was drafted:"
                     f" {', '.join(skipped)}. Type /verify for a fresh request.")
    return "\n".join(lines)


def nothing_to_verify_card(no_proof: list[Point]) -> str:
    lines = ["<b>📨 Nothing new to verify</b>", "No draft points with a proof reference."]
    if no_proof:
        lines.append(_no_proof_line(no_proof))
    return "\n".join(lines)


def verdict_panel(waiting: list[Point], total: int) -> tuple[str, dict]:
    if not waiting:
        return "<b>🔎 No points are waiting on a coordinator.</b>", {"inline_keyboard": []}
    lines = ["<b>🔎 Waiting on the coordinator</b>", "Record each verdict when you hear back.", ""]
    for p in waiting:
        lines += [f"<b>{escape(p.id)}</b> · {escape(p.section)}", escape(p.text), ""]
    if total > len(waiting):
        lines.append(f"…and {total - len(waiting)} more. Record these first.")
    rows = [[(f"✅ {p.id} verified", f"{VERDICT_OK}:{p.id}"), (f"❌ {p.id} refuted", f"{VERDICT_BAD}:{p.id}")]
            for p in waiting]
    return "\n".join(lines).rstrip(), keyboard(rows)


def ask_note_card(point: Point) -> str:
    return (f"What did the coordinator say is wrong with <b>{escape(point.id)}</b>?\n"
            f"<i>{escape(point.text)}</i>\n\n"
            "Type their note as your next message. /cancel to stop.")


def refuted_card(point: Point) -> str:
    return (f"❌ <b>{escape(point.id)}</b> marked as refuted.\nNote: {escape(point.note)}\n\n"
            "Fix it in your points file. On the next import it goes back to draft and joins the next /verify.")


def bank_summary(bank: list[Point]) -> str:
    if not bank:
        return "<b>📚 Your points bank is empty.</b> Start the bot with --points &lt;file&gt; to load it."
    counts = {s: sum(p.status == s for p in bank) for s in ("verified", "sent", "draft", "refuted")}
    lines = ["<b>📚 Points bank</b>", " · ".join(f"{n} {s}" for s, n in counts.items())]
    for p in bank:
        if p.status == "refuted":
            lines.append(f"❌ {escape(p.id)}: {escape(p.note)}")
    no_proof = [p for p in bank if p.status == "draft" and not p.proof.strip()]
    if no_proof:
        lines.append(_no_proof_line(no_proof))
    return "\n".join(lines)


def _no_proof_line(pts: list[Point]) -> str:
    ids = ", ".join(escape(p.id) for p in pts)
    return f"Held back, no proof reference: {ids}. Add a proof in your points file to include them."
