import json
import logging

import pytest
import requests

from placement_agent import doctor
from placement_agent.llm import LLMError
from placement_agent.telegram import Telegram

TOKEN = "123456:" + "A" * 35
GOOD_ENV = {"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": "111", "STUDENT_NAME": "Test Student"}


class FakeTelegram:
    def __init__(self, me=None, chat=None):
        self.chat_id = "111"
        self.me, self.chat = me, chat
        self.sent, self.calls = [], []

    def get_me(self):
        self.calls.append("getMe")
        return self.me

    def get_chat(self):
        self.calls.append("getChat")
        return self.chat

    def send_message(self, text, keyboard=None):
        self.sent.append(text)
        return 1


ME = {"username": "sample_placement_bot"}
PRIVATE = {"type": "private", "first_name": "Sample"}


def statuses(checks):
    return {c.label: c.status for c in checks}


@pytest.fixture
def env_file(tmp_path):
    path = tmp_path / ".env"
    path.write_text("# test\n")
    return path


def test_complete_env_passes(env_file):
    assert set(statuses(doctor.check_env(GOOD_ENV, env_file)).values()) == {"ok"}


@pytest.mark.parametrize("env, label, status", [
    ({}, "TELEGRAM_BOT_TOKEN", "fail"),
    ({}, "TELEGRAM_CHAT_ID", "fail"),
    ({**GOOD_ENV, "TELEGRAM_BOT_TOKEN": "not-a-token"}, "TELEGRAM_BOT_TOKEN", "warn"),
    ({**GOOD_ENV, "TELEGRAM_CHAT_ID": "@me"}, "TELEGRAM_CHAT_ID", "fail"),
    ({**GOOD_ENV, "TELEGRAM_CHAT_ID": "-100123"}, "TELEGRAM_CHAT_ID", "ok"),
    ({**GOOD_ENV, "STUDENT_NAME": " "}, "STUDENT_NAME", "warn"),
])
def test_env_problems(env, label, status, env_file):
    assert statuses(doctor.check_env(env, env_file))[label] == status


def test_missing_env_file_is_a_warning(tmp_path):
    assert statuses(doctor.check_env(GOOD_ENV, tmp_path / ".env"))[".env file"] == "warn"


def test_working_token_and_private_chat_pass_and_nothing_is_sent():
    tg = FakeTelegram(ME, PRIVATE)
    checks = doctor.check_telegram(tg)
    assert [(c.status, c.detail) for c in checks] == [
        ("ok", "works, bot @sample_placement_bot"), ("ok", "private chat with Sample")]
    assert tg.sent == []


def test_bad_token_stops_before_checking_the_chat():
    tg = FakeTelegram(None, PRIVATE)
    assert statuses(doctor.check_telegram(tg)) == {"Telegram token": "fail"}
    assert tg.calls == ["getMe"]


def test_unreachable_chat_fails_with_a_hint():
    checks = doctor.check_telegram(FakeTelegram(ME, None))
    assert checks[-1].status == "fail" and "send your bot any message first" in checks[-1].detail


def test_group_chat_is_a_warning():
    checks = doctor.check_telegram(FakeTelegram(ME, {"type": "group", "title": "Batch"}))
    assert checks[-1].status == "warn" and "anyone in this chat" in checks[-1].detail


def test_send_test_sends_exactly_one_message():
    tg = FakeTelegram(ME, PRIVATE)
    checks = doctor.check_telegram(tg, send_test=True)
    assert len(tg.sent) == 1 and statuses(checks)["Test message"] == "ok"


def test_llm_check():
    assert doctor.check_llm(lambda prompt: "OK").status == "ok"

    def missing(prompt):
        raise LLMError("the claude CLI is not installed")

    check = doctor.check_llm(missing)
    assert check.status == "warn" and "verified wording" in check.detail


def write_points(path, items):
    path.write_text(json.dumps(items))
    return path


def test_points_file_summary_and_warnings(tmp_path):
    (tmp_path / "data").mkdir()
    path = write_points(tmp_path / "data" / "points.json", [
        {"id": "A", "section": "Projects", "text": "Ran 3 A/B tests.", "proof": "r", "status": "verified"},
        {"id": "B", "section": "Projects", "text": "x" * 130, "proof": "r", "status": "verified"},
        {"id": "C", "section": "Projects", "text": "Did a thing.", "status": "draft"},
    ])
    checks = doctor.check_points(path, tmp_path)
    assert checks[0].status == "ok" and checks[0].detail == "3 points (1 draft, 0 sent, 2 verified, 0 refuted)"
    assert statuses(checks) == {"Points file": "ok", "Points over 124 characters": "warn",
                                "Drafts without proof": "warn"}
    assert "B (130)" in checks[1].detail


@pytest.mark.parametrize("content, message", [
    ("not json", "Expecting value"),
    (json.dumps([{"id": "A", "section": "S", "text": "t"}, {"id": "A", "section": "S", "text": "u"}]),
     "appears more than once"),
    (json.dumps([{"id": "A", "section": "S"}]), "missing text"),
    (json.dumps({"id": "A"}), "must be a JSON list"),
])
def test_broken_points_file_fails_with_the_reason(tmp_path, content, message):
    path = tmp_path / "points.json"
    path.write_text(content)
    checks = doctor.check_points(path, tmp_path)
    assert checks[0].status == "fail" and message in checks[0].detail


def test_missing_points_file_fails(tmp_path):
    assert doctor.check_points(tmp_path / "nope.json", tmp_path)[0].status == "fail"


def test_no_verified_points_is_a_warning(tmp_path):
    path = write_points(tmp_path / "points.json", [{"id": "A", "section": "S", "text": "t", "proof": "p"}])
    assert "Apply has nothing to tailor" in doctor.check_points(path, tmp_path / "elsewhere")[0].detail


def test_real_points_kept_in_the_repo_outside_data_are_flagged(tmp_path):
    path = write_points(tmp_path / "my_points.json",
                        [{"id": "A", "section": "S", "text": "t", "proof": "p", "status": "verified"}])
    assert statuses(doctor.check_points(path, tmp_path))["Points file location"] == "warn"


def test_run_does_not_contact_telegram_when_env_is_broken(env_file, tmp_path):
    made = []
    checks = doctor.run({}, env_file, lambda token, chat: made.append(1), lambda p: "OK", None, tmp_path)
    assert made == [] and statuses(checks)["Telegram"] == "warn"
    assert "problem(s) to fix" in doctor.report(checks)


def test_run_all_good(env_file, tmp_path):
    path = write_points(tmp_path / "data.json", [{"id": "A", "section": "S", "text": "t", "status": "verified"}])
    checks = doctor.run(GOOD_ENV, env_file, lambda token, chat: FakeTelegram(ME, PRIVATE), lambda p: "OK",
                        path, tmp_path / "elsewhere")
    assert all(c.status == "ok" for c in checks)
    assert doctor.report(checks).endswith("Ready to run the bot.")


def test_cli_exits_non_zero_on_failure(monkeypatch, capsys):
    from placement_agent import __main__ as cli
    monkeypatch.setattr(cli, "load_env", lambda path: None)  # never read a real .env in tests
    for key in GOOD_ENV:
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["doctor", "--no-llm"])
    assert exit_info.value.code == 1 and "[FAIL] TELEGRAM_BOT_TOKEN" in capsys.readouterr().out


def test_telegram_errors_never_log_the_token(monkeypatch, caplog):
    def refuse(url, **kwargs):
        raise requests.ConnectionError(f"Max retries exceeded with url: {url}")

    monkeypatch.setattr(requests, "post", refuse)
    with caplog.at_level(logging.ERROR):
        assert Telegram(TOKEN, "111").get_me() is None
    assert TOKEN not in caplog.text and "/bot<token>/getMe" in caplog.text
