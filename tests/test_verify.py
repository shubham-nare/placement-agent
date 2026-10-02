import json
from datetime import datetime, timedelta

import pytest

from placement_agent import agent, points, verify
from placement_agent.models import IST, Point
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


def type_text(text, chat=CHAT):
    return {"update_id": 1, "message": {"message_id": 50, "chat": {"id": int(chat)}, "text": text}}


def press(data, chat=CHAT, message_id=7):
    return {"update_id": 1, "callback_query": {
        "id": "cb", "data": data, "message": {"message_id": message_id, "chat": {"id": int(chat)}}}}


def buttons(keyboard):
    return [(b["text"], b["callback_data"]) for row in (keyboard or {}).get("inline_keyboard", []) for b in row]


A = Point("A", "Projects", "Ran 3 A/B tests on sign-up.", proof="Report", status="draft")
B = Point("B", "Work experience", "Automated the weekly report, saving 6 hrs a week.", proof="Email", status="draft")
NO_PROOF = Point("C", "Projects", "Tagged skills with 91% accuracy.", status="draft")
DONE = Point("D", "Projects", "Interviewed 25 residents.", proof="Letter", status="verified")


@pytest.fixture
def env():
    store = Store()
    points.import_points(store, [A, B, NO_PROOF, DONE], NOW)
    return store, FakeTelegram()


def run(store, tg, update, now=NOW):
    agent.handle_update(update, store, tg, now, student_name="Test Student")


def request_id_from(tg):
    """The id on the most recent "I've sent it" button."""
    for _, keyboard in reversed(tg.sent):
        for _, data in buttons(keyboard):
            if data.startswith("vs:"):
                return int(data.split(":")[1])
    raise AssertionError("no verification request was sent")


def test_verify_drafts_a_request_but_sends_nothing_and_changes_no_status(env):
    store, tg = env
    run(store, tg, type_text("/verify"))
    text, keyboard = tg.sent[0]
    assert "Copy the text below and send it to your placement coordinator yourself" in text
    assert "[A] Projects" in text and "Proof: Report" in text and "[B] Work experience" in text
    assert "Tagged skills" not in text and "Held back, no proof reference: C" in text
    assert "Interviewed 25" not in text  # already verified
    assert "Test Student" in text
    assert [label for label, _ in buttons(keyboard)] == ["📤 I've sent it", "Not now"]
    assert len(tg.sent) == 1  # nothing is waiting yet, so no verdict panel
    assert [p.status for p in store.list_points()] == ["draft", "draft", "draft", "verified"]
    assert [e["type"] for e in store.events()][-1] == "verify:drafted"


def test_ive_sent_it_marks_points_sent_and_shows_verdict_buttons(env):
    store, tg = env
    run(store, tg, type_text("/verify"))
    run(store, tg, press(f"vs:{request_id_from(tg)}"))
    assert store.get_point("A").status == "sent" and store.get_point("B").status == "sent"
    assert store.get_point("C").status == "draft"
    assert "Marked as sent on Fri 02 Oct, 10:00 AM: A, B." in tg.edits[-1][1]
    panel, keyboard = tg.sent[-1]
    assert "Waiting on the coordinator" in panel
    assert buttons(keyboard) == [("✅ A verified", "vv:A"), ("❌ A refuted", "vx:A"),
                                 ("✅ B verified", "vv:B"), ("❌ B refuted", "vx:B")]
    last = store.point_events("A")[-1]
    assert (last["type"], json.loads(last["detail"])["from"]) == ("point:sent", "draft")


def test_point_changed_after_drafting_is_not_marked_sent(env):
    store, tg = env
    run(store, tg, type_text("/verify"))
    points.revise(store, "A", NOW, "Ran 2 A/B tests on sign-up.")
    run(store, tg, press(f"vs:{request_id_from(tg)}"))
    assert store.get_point("A").status == "draft" and store.get_point("B").status == "sent"
    assert "Not marked, because they changed or were already sent after this request was drafted: A" in tg.edits[-1][1]


def test_not_now_keeps_points_in_draft_and_closes_the_request(env):
    store, tg = env
    run(store, tg, type_text("/verify"))
    request_id = request_id_from(tg)
    run(store, tg, press(f"vn:{request_id}"))
    assert "Not sent" in tg.edits[-1][1]
    run(store, tg, press(f"vs:{request_id}"))
    assert tg.toasts[-1] == "This request is already closed."
    assert all(p.status != "sent" for p in store.list_points())


def test_a_request_can_only_be_marked_sent_once(env):
    store, tg = env
    run(store, tg, type_text("/verify"))
    request_id = request_id_from(tg)
    run(store, tg, press(f"vs:{request_id}"))
    events_before = len(store.events())
    run(store, tg, press(f"vs:{request_id}"))
    assert tg.toasts[-1] == "This request is already closed." and len(store.events()) == events_before


def test_verified_button_records_the_verdict_and_refreshes_the_panel(env):
    store, tg = env
    run(store, tg, type_text("/verify"))
    run(store, tg, press(f"vs:{request_id_from(tg)}"))
    run(store, tg, press("vv:A", message_id=9))
    assert store.get_point("A").status == "verified"
    message_id, panel, keyboard = tg.edits[-1]
    assert message_id == 9 and "Ran 3 A/B" not in panel
    assert buttons(keyboard) == [("✅ B verified", "vv:B"), ("❌ B refuted", "vx:B")]


def test_refuted_button_asks_for_the_note_and_the_next_message_is_recorded(env):
    store, tg = env
    run(store, tg, type_text("/verify"))
    run(store, tg, press(f"vs:{request_id_from(tg)}"))
    run(store, tg, press("vx:B"))
    assert store.get_point("B").status == "sent"  # nothing recorded until the note arrives
    assert "What did the coordinator say is wrong with <b>B</b>?" in tg.sent[-1][0]

    run(store, tg, type_text("Email says 5 hrs, not 6."), now=NOW + timedelta(minutes=10))
    point = store.get_point("B")
    assert (point.status, point.note) == ("refuted", "Email says 5 hrs, not 6.")
    assert "Fix it in your points file" in tg.sent[-2][0]
    assert buttons(tg.sent[-1][1]) == [("✅ A verified", "vv:A"), ("❌ A refuted", "vx:A")]
    assert json.loads(store.point_events("B")[-1]["detail"])["note"] == "Email says 5 hrs, not 6."


def test_a_late_message_is_not_taken_as_the_note(env):
    store, tg = env
    run(store, tg, type_text("/verify"))
    run(store, tg, press(f"vs:{request_id_from(tg)}"))
    run(store, tg, press("vx:B"))
    run(store, tg, type_text("hello"), now=NOW + verify.NOTE_WINDOW + timedelta(minutes=1))
    assert store.get_point("B").status == "sent"
    assert "/verify" in tg.sent[-1][0]  # the help text


def test_cancel_stops_waiting_for_the_note(env):
    store, tg = env
    run(store, tg, type_text("/verify"))
    run(store, tg, press(f"vs:{request_id_from(tg)}"))
    run(store, tg, press("vx:B"))
    run(store, tg, type_text("/cancel"))
    run(store, tg, type_text("Email says 5 hrs"))
    assert store.get_point("B").status == "sent"


def test_verdict_on_a_point_that_is_no_longer_sent_is_not_recorded(env):
    store, tg = env
    run(store, tg, type_text("/verify"))
    run(store, tg, press(f"vs:{request_id_from(tg)}"))
    points.revise(store, "A", NOW, "Ran 2 A/B tests on sign-up.")  # corrected while waiting
    run(store, tg, press("vv:A"))
    assert store.get_point("A").status == "draft"
    assert tg.toasts[-1] == "A is draft; nothing recorded."


def test_refuted_point_corrected_in_the_file_joins_the_next_request(env):
    store, tg = env
    run(store, tg, type_text("/verify"))
    run(store, tg, press(f"vs:{request_id_from(tg)}"))
    run(store, tg, press("vx:B"))
    run(store, tg, type_text("Email says 5 hrs, not 6."))
    fixed = Point("B", "Work experience", "Automated the weekly report, saving 5 hrs a week.", proof="Email")
    points.import_points(store, [fixed], NOW)
    assert store.get_point("B").status == "draft"
    tg.sent.clear()
    run(store, tg, type_text("/verify"))
    assert "saving 5 hrs a week" in tg.sent[0][0]
    assert "saving 6 hrs" not in tg.sent[0][0]


def test_verify_with_nothing_new_still_shows_points_waiting(env):
    store, tg = env
    run(store, tg, type_text("/verify"))
    run(store, tg, press(f"vs:{request_id_from(tg)}"))
    tg.sent.clear()
    run(store, tg, type_text("/verify"))
    assert "Nothing new to verify" in tg.sent[0][0] and "Held back, no proof reference: C" in tg.sent[0][0]
    assert "Waiting on the coordinator" in tg.sent[1][0]


def test_requests_are_capped_to_fit_one_message():
    store = Store()
    points.import_points(store, [Point(f"X{i}", "Projects", f"Did thing {i}.", proof="p") for i in range(12)], NOW)
    request_id, included, _ = verify.draft_request(store, NOW)
    assert len(included) == verify.MAX_POINTS


def test_long_points_are_split_across_requests_and_panels():
    store, tg = Store(), FakeTelegram()
    long_points = [Point(f"L{i}", "Projects", f"Point {i} " + "word " * 120, proof="p") for i in range(6)]
    points.import_points(store, long_points, NOW)
    run(store, tg, type_text("/verify"))
    text = tg.sent[0][0]
    assert len(text) < 4000 and 1 <= text.count("[L") < 6
    included = text.count("[L")
    run(store, tg, press(f"vs:{request_id_from(tg)}"))
    run(store, tg, type_text("/verify"))  # the rest go in a second request
    run(store, tg, press(f"vs:{request_id_from(tg)}"))
    assert all(p.status == "sent" for p in store.list_points()) and included < 6
    panel = tg.sent[-1][0]
    assert len(panel) < 4000 and "more. Record these first." in panel


def test_messages_and_buttons_from_another_chat_are_ignored(env):
    store, tg = env
    run(store, tg, type_text("/verify", chat="999"))
    run(store, tg, press("vv:A", chat="999"))
    assert tg.sent == [] and tg.edits == [] and store.get_point("A").status == "draft"


def test_points_command_summarises_the_bank(env):
    store, tg = env
    run(store, tg, type_text("/points"))
    assert "1 verified · 0 sent · 3 draft · 0 refuted" in tg.sent[0][0]


def test_unknown_text_gets_help(env):
    store, tg = env
    run(store, tg, type_text("hi"))
    assert "/verify" in tg.sent[0][0] and "/points" in tg.sent[0][0]


def test_unknown_name_is_a_visible_blank():
    assert verify.request_text([A]).endswith("Thank you,\n___")


def test_callback_data_fits_telegram_limit_for_the_longest_allowed_id(tmp_path):
    long_id = "X" * points.MAX_ID_BYTES
    store = Store()
    points.import_points(store, [Point(long_id, "Projects", "Did a thing.", proof="p", status="sent")], NOW)
    tg = FakeTelegram()
    verify.send_panel(store, tg)
    assert all(len(data.encode()) <= 64 for _, data in buttons(tg.sent[0][1]))

    path = tmp_path / "points.json"
    path.write_text(json.dumps([{"id": long_id + "X", "section": "Projects", "text": "t"}]))
    with pytest.raises(ValueError):
        points.load_points_file(path)
