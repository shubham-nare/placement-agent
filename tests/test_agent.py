from datetime import datetime, timedelta

import pytest

from placement_agent import agent, cards
from placement_agent.models import IST, Job
from placement_agent.portal import FixtureReader
from placement_agent.store import Store

NOW = datetime(2026, 10, 2, 10, 0, tzinfo=IST)
CHAT = "111"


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


class ListReader:
    def __init__(self, jobs):
        self.jobs = jobs

    def fetch_jobs(self):
        return self.jobs


def make_job(job_id="J1", **kw):
    defaults = dict(company="Acme <Labs>", role="APM", pay="CTC Rs 20 LPA", location="Bengaluru",
                    deadline=NOW + timedelta(days=3), eligible=True, jd_text="Build things. Use SQL.")
    return Job(id=job_id, **{**defaults, **kw})


def press(data, chat=CHAT, message_id=1):
    return {"update_id": 1, "callback_query": {
        "id": "cb", "data": data, "message": {"message_id": message_id, "chat": {"id": int(chat)}}}}


@pytest.fixture
def env():
    return Store(), FakeTelegram()


def run_check(store, tg, jobs, now=NOW):
    return agent.check_portal(ListReader(jobs), store, tg, lambda jd: "brief: " + jd[:20], now)


def labels(keyboard):
    return [b["text"] for row in keyboard["inline_keyboard"] for b in row]


def test_new_eligible_job_is_notified_once_with_three_choices(env):
    store, tg = env
    assert run_check(store, tg, [make_job()])["new"] == 1
    text, keyboard = tg.sent[0]
    assert "Acme &lt;Labs&gt;" in text and "CTC Rs 20 LPA" in text and "brief: Build things" in text
    assert labels(keyboard) == ["✅ Apply", "🚫 Ignore", "⏰ Remind me later"]
    assert run_check(store, tg, [make_job()])["new"] == 0
    assert len(tg.sent) == 1


def test_ineligible_closed_and_expired_jobs_are_not_notified(env):
    store, tg = env
    jobs = [make_job("A", eligible=False), make_job("B", is_open=False),
            make_job("C", deadline=NOW - timedelta(hours=1))]
    assert run_check(store, tg, jobs) == {"new": 0, "reminders": 0, "nudges": 0}
    assert tg.sent == []


def test_missing_pay_is_stated_not_invented(env):
    store, tg = env
    run_check(store, tg, [make_job(pay="")])
    assert "Pay: Not stated on the portal" in tg.sent[0][0]


def test_job_that_becomes_eligible_later_is_notified_then(env):
    store, tg = env
    run_check(store, tg, [make_job(eligible=False)])
    assert tg.sent == []
    assert run_check(store, tg, [make_job(eligible=True)])["new"] == 1


def test_apply_records_intent_and_says_nothing_was_submitted(env):
    store, tg = env
    run_check(store, tg, [make_job()])
    agent.handle_update(press("a:J1"), store, tg, NOW)
    assert store.get_decision("J1") == ("apply", None)
    _, text, keyboard = tg.edits[-1]
    assert "Nothing has been submitted yet" in text
    assert labels(keyboard) == ["Change my answer"]


def test_ignore_stops_reminders_and_nudges(env):
    store, tg = env
    run_check(store, tg, [make_job(deadline=NOW + timedelta(hours=30))])
    agent.handle_update(press("i:J1"), store, tg, NOW)
    later = NOW + timedelta(hours=27)
    sent = run_check(store, tg, [make_job(deadline=NOW + timedelta(hours=30))], now=later)
    assert sent == {"new": 0, "reminders": 0, "nudges": 0}


def test_remind_later_shows_options_then_reminds_when_due(env):
    store, tg = env
    job = make_job()
    run_check(store, tg, [job])
    agent.handle_update(press("l:J1"), store, tg, NOW)
    assert labels(tg.edits[-1][2])[:3] == ["In 3 hours", "Tonight 9 PM", "Tomorrow 9 AM"]

    agent.handle_update(press("r:J1:3h"), store, tg, NOW)
    assert store.get_decision("J1") == ("later", NOW + timedelta(hours=3))

    assert run_check(store, tg, [job], now=NOW + timedelta(hours=2))["reminders"] == 0
    assert run_check(store, tg, [job], now=NOW + timedelta(hours=3, minutes=1))["reminders"] == 1
    assert "Reminder" in tg.sent[-1][0] and labels(tg.sent[-1][1])[0] == "✅ Apply"
    assert run_check(store, tg, [job], now=NOW + timedelta(hours=4))["reminders"] == 0


def test_remind_times_are_in_ist():
    assert agent.remind_time("eve", NOW) == NOW.replace(hour=21, minute=0)
    assert agent.remind_time("eve", NOW.replace(hour=22)) == (NOW + timedelta(days=1)).replace(hour=21, minute=0)
    assert agent.remind_time("morn", NOW) == (NOW + timedelta(days=1)).replace(hour=9, minute=0)


def test_reminder_is_pulled_forward_to_two_hours_before_deadline(env):
    store, tg = env
    deadline = NOW + timedelta(hours=8)  # 6 PM; "Tonight 9 PM" would be too late
    run_check(store, tg, [make_job(deadline=deadline)])
    agent.handle_update(press("r:J1:eve"), store, tg, NOW)
    assert store.get_decision("J1") == ("later", deadline - timedelta(hours=2))


def test_reminder_refused_when_role_closes_too_soon(env):
    store, tg = env
    run_check(store, tg, [make_job(deadline=NOW + timedelta(hours=1))])
    agent.handle_update(press("r:J1:3h"), store, tg, NOW)
    assert store.get_decision("J1") is None
    assert "closes too soon" in tg.edits[-1][1]
    assert labels(tg.edits[-1][2])[0] == "✅ Apply"


def test_undecided_job_gets_one_last_call_before_deadline(env):
    store, tg = env
    job = make_job(deadline=NOW + timedelta(hours=30))
    run_check(store, tg, [job])
    assert run_check(store, tg, [job], now=NOW + timedelta(hours=20))["nudges"] == 0
    assert run_check(store, tg, [job], now=NOW + timedelta(hours=25))["nudges"] == 1
    assert "Closing soon" in tg.sent[-1][0]
    assert run_check(store, tg, [job], now=NOW + timedelta(hours=26))["nudges"] == 0


def test_apply_after_deadline_is_refused(env):
    store, tg = env
    run_check(store, tg, [make_job(deadline=NOW + timedelta(hours=5))])
    agent.handle_update(press("a:J1"), store, tg, NOW + timedelta(hours=6))
    assert store.get_decision("J1") is None
    assert "closed" in tg.edits[-1][1]


def test_job_removed_from_portal_is_closed_and_not_reminded(env):
    store, tg = env
    job = make_job()
    run_check(store, tg, [job])
    agent.handle_update(press("r:J1:3h"), store, tg, NOW)
    assert run_check(store, tg, [], now=NOW + timedelta(hours=4))["reminders"] == 0
    assert store.get_job("J1").is_open is False


def test_change_my_answer_brings_back_the_choices(env):
    store, tg = env
    run_check(store, tg, [make_job()])
    agent.handle_update(press("i:J1"), store, tg, NOW)
    agent.handle_update(press("c:J1"), store, tg, NOW)
    assert store.get_decision("J1") is None
    assert labels(tg.edits[-1][2])[0] == "✅ Apply"


def test_button_press_from_another_chat_is_ignored(env):
    store, tg = env
    run_check(store, tg, [make_job()])
    agent.handle_update(press("a:J1", chat="999"), store, tg, NOW)
    assert store.get_decision("J1") is None and tg.edits == []


def test_unknown_job_and_non_button_updates_do_not_crash(env):
    store, tg = env
    agent.handle_update(press("a:NOPE"), store, tg, NOW)
    agent.handle_update({"update_id": 2, "message": {"text": "hi"}}, store, tg, NOW)
    assert tg.edits == []


def test_every_step_is_logged_for_later_metrics(env):
    store, tg = env
    run_check(store, tg, [make_job()])
    agent.handle_update(press("a:J1"), store, tg, NOW)
    assert [e["type"] for e in store.events("J1")] == ["seen", "notified", "decision:apply"]


def test_callback_data_fits_telegram_limit():
    for row in cards.remind_buttons("X" * 40)["inline_keyboard"]:
        for button in row:
            assert len(button["callback_data"].encode()) <= 64


def test_fixture_reader_loads_sample_jobs():
    jobs = FixtureReader("fixtures/sample_jobs.json").fetch_jobs()
    assert [j.id for j in jobs] == ["S101", "S102", "S103"]
    assert jobs[0].deadline.tzinfo is not None and jobs[2].eligible is False
