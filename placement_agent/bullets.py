"""Tailored CV bullets for each role: proposed after Apply, then accepted, redone or adjusted by the student.

After Apply, the agent tailors bullets to the JD and stores them as a *proposed* set for
that job. The bullets message carries buttons:

    ✅ Looks good           accept the set for this role (it replaces any set accepted before)
    🔁 Redo                 tailor again; the new draft replaces this one
    #N: verified wording    put bullet N back to its verified text

A set is *stale* when a point it was built from is no longer verified with the same
text. A stale set cannot be accepted, and an accepted set that went stale is flagged
whenever it is shown. Pressing Apply again shows the accepted set instead of tailoring
again. Stage 3 reads the accepted set with `accepted_for()`. Nothing here submits anything.
"""

import json
import logging
from datetime import datetime
from typing import Callable

from . import cards
from .models import Job, Point
from .store import Store
from .tailor import TailorResult, describe

logger = logging.getLogger(__name__)

TailorFn = Callable[[str, list[Point]], TailorResult]
ACCEPT, REDO, USE_VERIFIED = cards.BULLETS_ACCEPT, cards.BULLETS_REDO, cards.BULLETS_VERIFIED
ACTIONS = {ACCEPT, REDO, USE_VERIFIED}


# --- core logic (no Telegram) ------------------------------------------------------------------

def to_records(result: TailorResult) -> list[dict]:
    """What is stored per bullet. `source` is the verified text the bullet was checked against."""
    return [{"point": b.point.id, "section": b.point.section, "text": b.text, "reworded": b.reworded,
             "source": b.point.text, "how": describe(b)} for b in result.bullets]


def stale_points(store: Store, bullet_set: dict) -> list[str]:
    """Points in the set that are no longer verified with the text the bullet was built from."""
    stale = []
    for b in bullet_set["bullets"]:
        point = store.get_point(b["point"])
        if point is None or point.status != "verified" or point.text != b["source"]:
            stale.append(b["point"])
    return stale


def accepted_for(store: Store, job_id: str) -> tuple[list[dict], list[str]] | None:
    """The bullets the student accepted for a job, and which of them have gone stale since. For Stage 3."""
    bullet_set = store.accepted_bullet_set(job_id)
    if bullet_set is None:
        return None
    return bullet_set["bullets"], stale_points(store, bullet_set)


def accept(store: Store, set_id: int, now: datetime) -> str:
    """Accept a proposed set. Returns "" on success, or why it cannot be accepted."""
    bullet_set = store.get_bullet_set(set_id)
    if bullet_set is None or bullet_set["status"] != "proposed":
        return "This draft can no longer be accepted."
    stale = stale_points(store, bullet_set)
    if stale:
        return f"{', '.join(stale)} changed since this draft. Press Redo."
    store.accept_bullet_set(set_id, now)
    store.log(now, bullet_set["job_id"], "bullets:accepted", json.dumps({"set": set_id}))
    return ""


def use_verified_wording(store: Store, set_id: int, n: int, now: datetime) -> str:
    """Put bullet n (1-based) of a proposed set back to its verified text. Returns "" or why not."""
    bullet_set = store.get_bullet_set(set_id)
    if bullet_set is None or bullet_set["status"] != "proposed":
        return "This draft can no longer be changed."
    if not 1 <= n <= len(bullet_set["bullets"]) or not bullet_set["bullets"][n - 1]["reworded"]:
        return f"Bullet {n} already uses the verified wording."
    bullet = bullet_set["bullets"][n - 1]
    bullet.update(text=bullet["source"], reworded=False, how=[f"{bullet['point']}: verified wording (your choice)"])
    store.set_bullets(set_id, bullet_set["bullets"])
    store.log(now, bullet_set["job_id"], "bullets:verified_wording",
              json.dumps({"set": set_id, "bullet": n, "point": bullet["point"]}))
    return ""


# --- Telegram --------------------------------------------------------------------------------

def alert_stale(store: Store, tg, now: datetime) -> int:
    """Tell the student once when accepted bullets for a role they are applying to go stale.

    Runs each portal-check cycle, after the points file is re-read. A set is alerted again only if a
    further point changes. Closed roles, past deadlines and roles no longer marked Apply are skipped.
    """
    sent = 0
    for bullet_set in store.accepted_bullet_sets():
        job = store.get_job(bullet_set["job_id"])
        decision = store.get_decision(bullet_set["job_id"])
        if (job is None or not job.is_open or (job.deadline and job.deadline <= now)
                or not decision or decision[0] != "apply"):
            continue
        stale = sorted(stale_points(store, bullet_set))
        key = f"stale_alert:{bullet_set['id']}"
        if not stale or json.loads(store.get_meta(key) or "[]") == stale:
            continue
        text, keyboard = render(job, bullet_set, store)
        if tg.send_message(cards.STALE_ALERT_HEADING + text, keyboard):
            store.set_meta(key, json.dumps(stale))
            store.log(now, job.id, "bullets:stale_alert", json.dumps({"set": bullet_set["id"], "points": stale}))
            sent += 1
    return sent


def on_apply(job: Job, store: Store, tg, tailor_fn: TailorFn, now: datetime) -> None:
    """After Apply: show the accepted bullets if there are any, otherwise tailor a new draft."""
    accepted = store.accepted_bullet_set(job.id)
    if accepted:
        tg.send_message(*render(job, accepted, store))
        store.log(now, job.id, "bullets:shown", json.dumps({"set": accepted["id"]}))
        return
    propose(job, store, tg, tailor_fn, now)


def propose(job: Job, store: Store, tg, tailor_fn: TailorFn, now: datetime) -> int | None:
    """Tailor bullets to the JD, store them as a proposed set and send them for review."""
    if not job.jd_text.strip():
        tg.send_message(cards.notice_card(job, "The portal gave no JD text for this role, so there is"
                                               " nothing to tailor the bullets to."))
        store.log(now, job.id, "tailor:skipped", "no JD text")
        return None
    try:
        result = tailor_fn(job.jd_text, store.list_points())
    except Exception:  # the Apply decision is already saved; tell the student rather than go quiet
        logger.exception("Tailoring failed for %s", job.id)
        tg.send_message(cards.notice_card(job, "I could not draft CV bullets this time. Your decision to"
                                               " apply is saved."))
        store.log(now, job.id, "tailor:failed")
        return None

    set_id = None
    if result.bullets:
        set_id = store.create_bullet_set(job.id, to_records(result), result.notes, now)
        message = render(job, store.get_bullet_set(set_id), store)
    else:
        message = (cards.bullets_card(job, [], result.notes, cards.BULLETS_DRAFT), None)
    if tg.send_message(*message):
        store.log(now, job.id, "tailored", json.dumps({
            "set": set_id,
            "reworded": [b.point.id for b in result.bullets if b.reworded],
            "verified_text": [b.point.id for b in result.bullets if not b.reworded]}))
    return set_id


def render(job: Job, bullet_set: dict, store: Store) -> tuple[str, dict]:
    stale = stale_points(store, bullet_set) if bullet_set["status"] != "replaced" else []
    status = bullet_set["status"]
    footer = []
    if stale:
        footer.append(f"⚠️ {', '.join(stale)} changed since these were drafted. Press Redo for a fresh draft.")
    if status == "accepted":
        subtitle = cards.BULLETS_ACCEPTED
    elif status == "replaced":
        subtitle = cards.BULLETS_REPLACED
    else:
        subtitle = cards.BULLETS_DRAFT
    text = cards.bullets_card(job, bullet_set["bullets"], bullet_set["notes"], subtitle, footer)
    if status == "replaced":
        return text, {"inline_keyboard": []}
    return text, cards.bullet_buttons(bullet_set["id"], bullet_set["bullets"],
                                      can_accept=status == "proposed" and not stale,
                                      can_edit=status == "proposed")


def handle_callback(action: str, arg: str, cq: dict, store: Store, tg, now: datetime,
                    tailor_fn: TailorFn | None) -> None:
    message_id = cq["message"]["message_id"]
    set_part, _, n = arg.partition(":")
    bullet_set = store.get_bullet_set(int(set_part)) if set_part.isdigit() else None
    job = store.get_job(bullet_set["job_id"]) if bullet_set else None
    if bullet_set is None or job is None:
        tg.answer_callback(cq["id"], "I no longer have this draft.")
        return
    if bullet_set["status"] == "replaced":
        tg.edit_message(message_id, *render(job, bullet_set, store))
        tg.answer_callback(cq["id"], "This draft is out of date. Use the newest one.")
        return

    if action == ACCEPT:
        problem = accept(store, bullet_set["id"], now)
        tg.edit_message(message_id, *render(job, store.get_bullet_set(bullet_set["id"]), store))
        tg.answer_callback(cq["id"], problem or "Accepted for this role")
    elif action == USE_VERIFIED:
        problem = use_verified_wording(store, bullet_set["id"], int(n) if n.isdigit() else 0, now)
        tg.edit_message(message_id, *render(job, store.get_bullet_set(bullet_set["id"]), store))
        tg.answer_callback(cq["id"], problem or f"Bullet {n} now uses the verified wording")
    elif action == REDO:
        if tailor_fn is None:
            tg.answer_callback(cq["id"], "Tailoring is not switched on in this bot.")
            return
        tg.answer_callback(cq["id"], "Drafting again…")
        new_id = propose(job, store, tg, tailor_fn, now)
        if new_id:
            store.log(now, job.id, "bullets:redo", json.dumps({"set": bullet_set["id"], "new": new_id}))
            tg.edit_message(message_id, *render(job, store.get_bullet_set(bullet_set["id"]), store))
