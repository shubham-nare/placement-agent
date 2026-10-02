import json
from datetime import datetime, timedelta

import pytest

from placement_agent import agent, bullets, points, tailor
from placement_agent.models import IST, Job, Point
from placement_agent.store import Store

NOW = datetime(2026, 10, 2, 10, 0, tzinfo=IST)
CHAT = "111"

P1 = Point("P1", "Projects", "Ran 3 A/B tests on sign-up, raising completion by 18%.", proof="r", status="verified")
W2 = Point("W2", "Work experience", "Automated the weekly sales report with SQL, saving 6 hrs a week.", proof="e",
           status="verified")
JOB = Job(id="J1", company="Acme", role="APM", deadline=NOW + timedelta(days=3), eligible=True,
          jd_text="Run A/B tests and use SQL.")


class FakeTelegram:
    def __init__(self):
        self.chat_id = CHAT
        self.sent, self.edits, self.toasts = [], [], []

    def send_message(self, text, keyboard=None):
        self.sent.append((text, keyboard))
        return len(self.sent)

    def edit_message(self, message_id, text, keyboard=None):
        self.edits.append((message_id, text, keyboard))
        return True

    def answer_callback(self, callback_id, text=""):
        self.toasts.append(text)


class ScriptedTailor:
    """A tailor_fn that runs the real tailoring with an LLM answering from a script, and counts calls."""

    def __init__(self, *drafts):
        self.drafts = list(drafts)  # one {point id: bullet} dict per tailoring run
        self.calls = 0

    def __call__(self, jd, bank):
        self.calls += 1
        picks = self.drafts.pop(0)
        answer = json.dumps([{"id": i, "bullet": b} for i, b in picks.items()])
        return tailor.tailor(jd, bank, lambda prompt: answer)


GOOD = {"P1": "Ran 3 A/B tests on sign-up, lifting completion 18%", "W2": "Automated weekly sales reporting in SQL"}
GOOD_AGAIN = {"P1": "Lifted sign-up completion 18% through 3 A/B tests", "W2": "Saved 6 hrs a week with SQL reports"}


@pytest.fixture
def env():
    store, tg = Store(), FakeTelegram()
    points.import_points(store, [P1, W2], NOW)
    store.upsert_job(JOB, NOW)
    return store, tg


def press(data, message_id=5):
    return {"update_id": 1, "callback_query": {
        "id": "cb", "data": data, "message": {"message_id": message_id, "chat": {"id": int(CHAT)}}}}


def labels(keyboard):
    return [b["text"] for row in (keyboard or {}).get("inline_keyboard", []) for b in row]


def apply(store, tg, tailor_fn):
    agent.handle_update(press("a:J1", message_id=1), store, tg, NOW, tailor_fn)


def test_looks_good_accepts_the_set_for_the_role(env):
    store, tg = env
    apply(store, tg, ScriptedTailor(GOOD))
    agent.handle_update(press("ba:1"), store, tg, NOW)
    _, text, keyboard = tg.edits[-1]
    assert "Accepted for this role. Nothing has been submitted." in text
    assert labels(keyboard) == ["🔁 Redo"]
    assert tg.toasts[-1] == "Accepted for this role"
    accepted, stale = bullets.accepted_for(store, "J1")
    assert [b["text"] for b in accepted] == list(GOOD.values()) and stale == []
    assert store.events("J1")[-1]["type"] == "bullets:accepted"


def test_one_bullet_can_be_put_back_to_its_verified_wording(env):
    store, tg = env
    apply(store, tg, ScriptedTailor(GOOD))
    agent.handle_update(press("bv:1:2"), store, tg, NOW)
    _, text, keyboard = tg.edits[-1]
    assert f"2. [Work experience] {W2.text}" in text
    assert "W2: verified wording (your choice)" in text
    assert labels(keyboard) == ["✅ Looks good", "🔁 Redo", "#1: verified wording"]
    agent.handle_update(press("ba:1"), store, tg, NOW)
    assert [b["text"] for b in bullets.accepted_for(store, "J1")[0]] == [GOOD["P1"], W2.text]


def test_no_verified_wording_button_for_a_bullet_that_already_uses_it(env):
    store, tg = env
    fails = {"P1": "Ran 9 A/B tests", "W2": GOOD["W2"]}
    apply(store, tg, ScriptedTailor(fails))  # P1's retry gets the same answer, which fails again
    assert labels(tg.sent[-1][1]) == ["✅ Looks good", "🔁 Redo", "#2: verified wording"]
    agent.handle_update(press("bv:1:1"), store, tg, NOW)
    assert tg.toasts[-1] == "Bullet 1 already uses the verified wording."


def test_redo_replaces_the_draft_and_the_old_one_stops_working(env):
    store, tg = env
    tailor_fn = ScriptedTailor(GOOD, GOOD_AGAIN)
    apply(store, tg, tailor_fn)
    agent.handle_update(press("br:1"), store, tg, NOW, tailor_fn)
    assert tailor_fn.calls == 2
    assert GOOD_AGAIN["P1"] in tg.sent[-1][0] and labels(tg.sent[-1][1])[0] == "✅ Looks good"
    _, old_text, old_keyboard = tg.edits[-1]
    assert "Replaced by a newer draft." in old_text and labels(old_keyboard) == []
    assert store.get_bullet_set(1)["status"] == "replaced" and store.get_bullet_set(2)["status"] == "proposed"

    agent.handle_update(press("ba:1"), store, tg, NOW)
    assert tg.toasts[-1] == "This draft is out of date. Use the newest one."
    assert bullets.accepted_for(store, "J1") is None
    assert json.loads(store.events("J1")[-1]["detail"]) == {"set": 1, "new": 2}


def test_redo_after_accepting_keeps_the_accepted_set_until_a_new_one_is_accepted(env):
    store, tg = env
    tailor_fn = ScriptedTailor(GOOD, GOOD_AGAIN)
    apply(store, tg, tailor_fn)
    agent.handle_update(press("ba:1"), store, tg, NOW)
    agent.handle_update(press("br:1"), store, tg, NOW, tailor_fn)
    assert [b["text"] for b in bullets.accepted_for(store, "J1")[0]] == list(GOOD.values())
    agent.handle_update(press("ba:2"), store, tg, NOW)
    assert [b["text"] for b in bullets.accepted_for(store, "J1")[0]] == list(GOOD_AGAIN.values())
    assert store.get_bullet_set(1)["status"] == "replaced"


def test_pressing_apply_again_shows_the_accepted_bullets_without_tailoring(env):
    store, tg = env
    tailor_fn = ScriptedTailor(GOOD)
    apply(store, tg, tailor_fn)
    agent.handle_update(press("ba:1"), store, tg, NOW)
    agent.handle_update(press("c:J1", message_id=1), store, tg, NOW, tailor_fn)
    apply(store, tg, tailor_fn)
    assert tailor_fn.calls == 1
    assert "Accepted for this role" in tg.sent[-1][0] and labels(tg.sent[-1][1]) == ["🔁 Redo"]
    assert store.events("J1")[-1]["type"] == "bullets:shown"


def test_pressing_apply_again_before_accepting_drafts_afresh(env):
    store, tg = env
    tailor_fn = ScriptedTailor(GOOD, GOOD_AGAIN)
    apply(store, tg, tailor_fn)
    agent.handle_update(press("c:J1", message_id=1), store, tg, NOW, tailor_fn)
    apply(store, tg, tailor_fn)
    assert tailor_fn.calls == 2 and store.get_bullet_set(1)["status"] == "replaced"


def test_a_draft_whose_point_changed_cannot_be_accepted(env):
    store, tg = env
    apply(store, tg, ScriptedTailor(GOOD))
    points.revise(store, "P1", NOW, "Ran 2 A/B tests on sign-up, raising completion by 18%.")
    agent.handle_update(press("ba:1"), store, tg, NOW)
    assert tg.toasts[-1] == "P1 changed since this draft. Press Redo."
    _, text, keyboard = tg.edits[-1]
    assert "P1 changed since these were drafted" in text
    assert labels(keyboard) == ["🔁 Redo", "#1: verified wording", "#2: verified wording"]
    assert bullets.accepted_for(store, "J1") is None


def test_an_accepted_set_whose_point_changed_is_flagged(env):
    store, tg = env
    tailor_fn = ScriptedTailor(GOOD)
    apply(store, tg, tailor_fn)
    agent.handle_update(press("ba:1"), store, tg, NOW)
    points.revise(store, "W2", NOW, "Automated the weekly sales report with SQL, saving 5 hrs a week.")
    assert bullets.accepted_for(store, "J1")[1] == ["W2"]
    agent.handle_update(press("c:J1", message_id=1), store, tg, NOW, tailor_fn)
    apply(store, tg, tailor_fn)
    assert "W2 changed since these were drafted. Press Redo" in tg.sent[-1][0]


def test_redo_without_tailoring_switched_on_says_so(env):
    store, tg = env
    apply(store, tg, ScriptedTailor(GOOD))
    agent.handle_update(press("br:1"), store, tg, NOW, None)
    assert tg.toasts[-1] == "Tailoring is not switched on in this bot."
    assert store.get_bullet_set(1)["status"] == "proposed"


def test_failed_redo_keeps_the_current_draft(env):
    store, tg = env

    def broken(jd, bank):
        raise RuntimeError("boom")

    apply(store, tg, ScriptedTailor(GOOD))
    agent.handle_update(press("br:1"), store, tg, NOW, broken)
    assert "could not draft CV bullets" in tg.sent[-1][0]
    assert store.get_bullet_set(1)["status"] == "proposed"


def test_unknown_draft_does_not_crash(env):
    store, tg = env
    agent.handle_update(press("ba:99"), store, tg, NOW)
    agent.handle_update(press("bv:x"), store, tg, NOW)
    assert tg.toasts == ["I no longer have this draft.", "I no longer have this draft."]


def test_no_verified_points_means_no_set_and_no_buttons():
    store, tg = Store(), FakeTelegram()
    store.upsert_job(JOB, NOW)
    apply(store, tg, lambda jd, bank: tailor.tailor(jd, bank, None))
    assert "no verified points to tailor from" in tg.sent[-1][0] and tg.sent[-1][1] is None
    assert bullets.accepted_for(store, "J1") is None


def test_bullet_buttons_fit_telegram_limit():
    keyboard = bullets.cards.bullet_buttons(10**12, [{"reworded": True}] * 5, True, True)
    assert all(len(b["callback_data"].encode()) <= 64 for row in keyboard["inline_keyboard"] for b in row)


# --- alert when accepted bullets go stale ----------------------------------------------------

class ListReader:
    def __init__(self, jobs):
        self.jobs = jobs

    def fetch_jobs(self):
        return self.jobs


def check(store, tg, now=NOW, job=JOB):
    return agent.check_portal(ListReader([job]), store, tg, lambda jd: "", now)


def accepted_env(env):
    store, tg = env
    tailor_fn = ScriptedTailor(GOOD, GOOD_AGAIN)
    check(store, tg)
    apply(store, tg, tailor_fn)
    agent.handle_update(press("ba:1"), store, tg, NOW)
    return store, tg, tailor_fn


def test_accepted_bullets_that_go_stale_are_alerted_once(env):
    store, tg, _ = accepted_env(env)
    assert check(store, tg)["stale"] == 0

    points.revise(store, "W2", NOW, "Automated the weekly sales report with SQL, saving 5 hrs a week.")
    assert check(store, tg)["stale"] == 1
    text, keyboard = tg.sent[-1]
    assert text.startswith("<b>⚠️ Your accepted CV bullets for this role are out of date</b>")
    assert "W2 changed since these were drafted. Press Redo" in text
    assert labels(keyboard) == ["🔁 Redo"]
    assert json.loads(store.events("J1")[-1]["detail"]) == {"set": 1, "points": ["W2"]}

    assert check(store, tg)["stale"] == 0  # same stale point: no repeat

    points.revise(store, "P1", NOW, "Ran 2 A/B tests on sign-up, raising completion by 18%.")
    assert check(store, tg)["stale"] == 1  # a further point changed
    assert "P1, W2 changed" in tg.sent[-1][0]


def test_redo_from_the_alert_drafts_fresh_bullets(env):
    store, tg, tailor_fn = accepted_env(env)
    points.revise(store, "W2", NOW, "Automated the weekly sales report with SQL, saving 6 hrs a week!")
    points.mark_sent(store, "W2", NOW)
    points.mark_verified(store, "W2", NOW)
    check(store, tg)
    agent.handle_update(press("br:1"), store, tg, NOW, tailor_fn)
    assert tailor_fn.calls == 2 and store.get_bullet_set(2)["status"] == "proposed"


@pytest.mark.parametrize("change", ["ignored", "closed", "past deadline"])
def test_no_alert_for_roles_no_longer_being_applied_to(env, change):
    store, tg, _ = accepted_env(env)
    points.revise(store, "W2", NOW, "Automated the weekly sales report with SQL, saving 5 hrs a week.")
    job, now = JOB, NOW
    if change == "ignored":
        agent.handle_update(press("i:J1", message_id=1), store, tg, NOW)
    elif change == "closed":
        job = Job(**{**JOB.__dict__, "is_open": False})
    else:
        now = JOB.deadline + timedelta(minutes=1)
    assert check(store, tg, now=now, job=job)["stale"] == 0
