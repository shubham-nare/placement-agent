"""Verification requests: getting draft CV points verified by a placement coordinator.

The agent never contacts a coordinator. On `/verify` it drafts a request from the
`draft` points that have a proof reference and shows it on Telegram. The student
sends it themself and presses "I've sent it"; only then are those points marked
`sent`, and only if they are unchanged since the request was drafted. When the
coordinator replies, the student records each verdict with a button. "Refuted"
asks for the coordinator's note, which the student types as the next message.

Corrections happen in the points file: a changed text goes back to `draft` on the
next import and joins the next request.

Telegram commands: /verify, /points, /cancel, /help.
"""

import json
from datetime import datetime, timedelta
from html import escape

from . import cards, points
from .models import Point
from .store import Store

MAX_POINTS = 10                      # per request and per verdict panel, to stay inside one Telegram message
MAX_MESSAGE_CHARS = 3500             # Telegram allows 4096; leave room for the card around the request
NOTE_WINDOW = timedelta(minutes=30)  # how long after pressing "refuted" a typed message counts as the note
SENT, NOT_NOW, VERIFIED, REFUTED = cards.VERIFY_SENT, cards.VERIFY_NOT_NOW, cards.VERDICT_OK, cards.VERDICT_BAD
ACTIONS = {SENT, NOT_NOW, VERIFIED, REFUTED}


# --- core logic (no Telegram) ------------------------------------------------------------------

def ready_points(store: Store) -> tuple[list[Point], list[Point]]:
    """Draft points that can go in a request, and draft points held back for lack of a proof reference."""
    drafts = store.list_points("draft")
    return [p for p in drafts if p.proof.strip()], [p for p in drafts if not p.proof.strip()]


def request_text(pts: list[Point], student_name: str = "___") -> str:
    lines = ["Subject: Request to verify CV points", "",
             "Dear Coordinator,", "",
             "Please verify the following points from my CV against the proof listed for each.",
             "For each point, a reply of \"Verified\" or \"Not verified\" with what is wrong is enough.", ""]
    for i, p in enumerate(pts, 1):
        lines += [f"{i}. [{p.id}] {p.section}", f"   {p.text}", f"   Proof: {p.proof}", ""]
    lines += ["Thank you,", student_name or "___"]
    return "\n".join(lines)


def draft_request(store: Store, now: datetime) -> tuple[int | None, list[Point], list[Point]]:
    """Record a request for the ready points. Returns (request id or None, included, held back)."""
    ready, no_proof = ready_points(store)
    ready = _fit(ready[:MAX_POINTS], lambda pts: request_text(pts))
    if not ready:
        return None, [], no_proof
    snapshot = [{"id": p.id, "section": p.section, "text": p.text, "proof": p.proof} for p in ready]
    request_id = store.create_verify_request(snapshot, now)
    store.log(now, None, "verify:drafted", json.dumps({"request": request_id, "points": [p.id for p in ready]}))
    return request_id, ready, no_proof


def mark_request_sent(store: Store, request_id: int, now: datetime) -> tuple[list[str], list[str]]:
    """The student says they sent the request. Marks unchanged draft points `sent`. Returns (marked, skipped)."""
    request = store.get_verify_request(request_id)
    if request is None or request["outcome"]:
        raise ValueError("this request is already closed")
    marked, skipped = [], []
    for shown in request["points"]:
        point = store.get_point(shown["id"])
        if point and point.status == "draft" and (point.text, point.proof) == (shown["text"], shown["proof"]):
            points.mark_sent(store, point.id, now)
            marked.append(point.id)
        else:
            skipped.append(shown["id"])
    store.close_verify_request(request_id, "sent", now)
    store.log(now, None, "verify:sent", json.dumps({"request": request_id, "marked": marked, "skipped": skipped}))
    return marked, skipped


def dismiss_request(store: Store, request_id: int, now: datetime) -> None:
    request = store.get_verify_request(request_id)
    if request is None or request["outcome"]:
        raise ValueError("this request is already closed")
    store.close_verify_request(request_id, "dismissed", now)
    store.log(now, None, "verify:dismissed", json.dumps({"request": request_id}))


# --- Telegram --------------------------------------------------------------------------------

def handle_text(text: str, store: Store, tg, now: datetime, student_name: str = "___") -> None:
    """A typed message from the owner: a command, or the note for a point just marked refuted."""
    text = text.strip()
    command = text.split()[0].split("@")[0].lower() if text.startswith("/") else ""
    if command == "/verify":
        send_request(store, tg, now, student_name)
        send_panel(store, tg)
    elif command == "/points":
        tg.send_message(cards.bank_summary(store.list_points()))
    elif command == "/cancel":
        store.set_meta("awaiting_note", "")
        tg.send_message("Cancelled. Nothing was recorded.")
    elif not command and _awaiting_note(store, now):
        _record_refuted(_awaiting_note(store, now), text, store, tg, now)
    else:
        tg.send_message(cards.HELP_TEXT)


def handle_callback(action: str, arg: str, cq: dict, store: Store, tg, now: datetime) -> None:
    message_id = cq["message"]["message_id"]
    if action in (SENT, NOT_NOW):
        request_id = int(arg) if arg.isdigit() else -1
        request = store.get_verify_request(request_id)
        if request is None or request["outcome"]:
            tg.answer_callback(cq["id"], "This request is already closed.")
            return
        if action == NOT_NOW:
            dismiss_request(store, request_id, now)
            tg.edit_message(message_id, cards.request_closed_card("Not sent. Type /verify when you're ready."))
            tg.answer_callback(cq["id"], "Not sent")
            return
        marked, skipped = mark_request_sent(store, request_id, now)
        tg.edit_message(message_id, cards.request_closed_card(cards.sent_summary(marked, skipped, now)))
        tg.answer_callback(cq["id"], f"{len(marked)} point(s) marked as sent")
        send_panel(store, tg)
        return

    point = store.get_point(arg)
    if point is None or point.status != "sent":
        state = f"is {point.status}" if point else "is no longer in the bank"
        tg.answer_callback(cq["id"], f"{arg} {state}; nothing recorded.")  # toasts are plain text
        _refresh_panel(store, tg, message_id)
        return
    if action == VERIFIED:
        points.mark_verified(store, point.id, now)
        tg.answer_callback(cq["id"], f"{point.id} verified")
        _refresh_panel(store, tg, message_id)
    else:
        store.set_meta("awaiting_note", f"{point.id}|{(now + NOTE_WINDOW).isoformat()}")
        tg.answer_callback(cq["id"], "Type the coordinator's note")
        tg.send_message(cards.ask_note_card(point))


def send_request(store: Store, tg, now: datetime, student_name: str = "___") -> int | None:
    request_id, included, no_proof = draft_request(store, now)
    if request_id is None:
        tg.send_message(cards.nothing_to_verify_card(no_proof))
        return None
    text = cards.request_card(included, no_proof, request_text(included, student_name))
    tg.send_message(text, cards.request_buttons(request_id))
    return request_id


def send_panel(store: Store, tg) -> None:
    """Verdict buttons for every point waiting on a coordinator, if there are any."""
    if store.list_points("sent"):
        tg.send_message(*_panel(store))


def _refresh_panel(store: Store, tg, message_id: int) -> None:
    tg.edit_message(message_id, *_panel(store))


def _panel(store: Store) -> tuple[str, dict]:
    waiting = store.list_points("sent")
    shown = _fit(waiting[:MAX_POINTS], lambda pts: cards.verdict_panel(pts, len(waiting))[0])
    return cards.verdict_panel(shown, len(waiting))


def _fit(pts: list[Point], render) -> list[Point]:
    """Drop points from the end until the message fits; the rest wait for the next one. Keeps at least one."""
    pts = list(pts)
    while len(pts) > 1 and len(render(pts)) > MAX_MESSAGE_CHARS:
        pts.pop()
    return pts


def _awaiting_note(store: Store, now: datetime) -> str:
    point_id, _, until = (store.get_meta("awaiting_note") or "").partition("|")
    if point_id and until and now <= datetime.fromisoformat(until):
        return point_id
    return ""


def _record_refuted(point_id: str, note: str, store: Store, tg, now: datetime) -> None:
    store.set_meta("awaiting_note", "")
    point = store.get_point(point_id)
    if point is None or point.status != "sent":
        tg.send_message(f"{escape(point_id)} is no longer waiting on a coordinator, so the note was not recorded.")
        return
    points.mark_refuted(store, point_id, now, note)
    tg.send_message(cards.refuted_card(store.get_point(point_id)))
    send_panel(store, tg)
