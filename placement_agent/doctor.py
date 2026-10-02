"""`python -m placement_agent doctor`: check the setup before running the bot. Sends nothing.

Checks `.env`, that the Telegram token works and the chat id is reachable (read-only
`getMe` / `getChat`), that the `claude` CLI answers, and that the points file loads and
is ready to use. `--send-test` additionally sends one test message to the owner's chat.

Each check returns a `Check`. Status is "ok", "warn" (the bot runs, but something is off)
or "fail" (the bot cannot work). Output is plain ASCII so it prints on any console.
"""

import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

from . import points as points_mod
from .llm import LLMError
from .tailor import MAX_CHARS

TOKEN_RE = re.compile(r"\d+:[A-Za-z0-9_-]{30,}")


@dataclass
class Check:
    status: str  # ok | warn | fail
    label: str
    detail: str = ""


def check_env(env: Mapping[str, str], env_file: Path) -> list[Check]:
    checks = []
    if not env_file.exists():
        checks.append(Check("warn", ".env file", f"{env_file} not found; copy .env.example to .env and fill it in"))
    token, chat_id = env.get("TELEGRAM_BOT_TOKEN", ""), env.get("TELEGRAM_CHAT_ID", "")
    if not token:
        checks.append(Check("fail", "TELEGRAM_BOT_TOKEN", "not set; get one from @BotFather"))
    elif not TOKEN_RE.fullmatch(token):
        checks.append(Check("warn", "TELEGRAM_BOT_TOKEN", "set, but does not look like '<digits>:<letters>'"))
    else:
        checks.append(Check("ok", "TELEGRAM_BOT_TOKEN", "set"))
    if not chat_id:
        checks.append(Check("fail", "TELEGRAM_CHAT_ID", "not set; see .env.example for how to find it"))
    elif not re.fullmatch(r"-?\d+", chat_id):
        checks.append(Check("fail", "TELEGRAM_CHAT_ID", f"{chat_id!r} is not a number"))
    else:
        checks.append(Check("ok", "TELEGRAM_CHAT_ID", chat_id))
    if env.get("STUDENT_NAME", "").strip():
        checks.append(Check("ok", "STUDENT_NAME", env["STUDENT_NAME"].strip()))
    else:
        checks.append(Check("warn", "STUDENT_NAME", "not set; verification requests will be signed ___"))
    return checks


def check_telegram(tg, send_test: bool = False) -> list[Check]:
    me = tg.get_me()
    if not me:
        return [Check("fail", "Telegram token", "Telegram rejected it or could not be reached")]
    checks = [Check("ok", "Telegram token", f"works, bot @{me.get('username', '?')}")]
    chat = tg.get_chat()
    if not chat:
        checks.append(Check("fail", "Telegram chat",
                            f"the bot cannot reach chat {tg.chat_id}; send your bot any message first,"
                            " then check TELEGRAM_CHAT_ID"))
        return checks
    who = chat.get("first_name") or chat.get("title") or chat.get("username") or "?"
    kind = chat.get("type", "?")
    checks.append(Check("ok" if kind == "private" else "warn", "Telegram chat",
                        f"{kind} chat with {who}" + ("" if kind == "private" else
                                                     "; anyone in this chat could press the buttons")))
    if send_test:
        sent = tg.send_message("✅ Placement agent setup check: this chat will get role cards and CV bullets.")
        checks.append(Check("ok" if sent else "fail", "Test message", "sent" if sent else "could not be sent"))
    return checks


def check_llm(ask: Callable[[str], str]) -> Check:
    try:
        ask("Reply with the single word OK.")
    except LLMError as exc:
        return Check("warn", "claude CLI", f"{exc}; the bot will use JD openings and verified wording instead")
    return Check("ok", "claude CLI", "answers")


def check_points(path: Path, root: Path) -> list[Check]:
    try:
        bank = points_mod.load_points_file(path)
    except FileNotFoundError:
        return [Check("fail", "Points file", f"{path} not found")]
    except (ValueError, TypeError, AttributeError) as exc:  # JSONDecodeError is a ValueError
        return [Check("fail", "Points file", f"{path}: {exc}")]

    counts = Counter(p.status for p in bank)
    summary = ", ".join(f"{counts[s]} {s}" for s in points_mod.STATUSES)
    checks = [Check("ok" if counts["verified"] else "warn", "Points file",
                    f"{len(bank)} points ({summary})" + ("" if counts["verified"] else
                                                         "; no verified points, so Apply has nothing to tailor"))]
    resolved, data_dir = path.resolve(), (root / "data").resolve()
    if resolved.is_relative_to(root.resolve()) and not resolved.is_relative_to(data_dir) \
            and not resolved.is_relative_to((root / "fixtures").resolve()):
        checks.append(Check("warn", "Points file location",
                            "inside the repo but outside data/; real points belong in data/ (gitignored)"))
    long = [f"{p.id} ({len(p.text)})" for p in bank if len(p.text) > MAX_CHARS]
    if long:
        checks.append(Check("warn", f"Points over {MAX_CHARS} characters",
                            f"{', '.join(long)}; if a rewording fails, the fallback won't fit one line"))
    no_proof = [p.id for p in bank if p.status == "draft" and not p.proof.strip()]
    if no_proof:
        checks.append(Check("warn", "Drafts without proof", f"{', '.join(no_proof)}; /verify holds these back"))
    return checks


def run(env: Mapping[str, str], env_file: Path, make_tg, ask: Callable[[str], str] | None,
        points_path: Path | None, root: Path, send_test: bool = False) -> list[Check]:
    checks = check_env(env, env_file)
    if not any(c.status == "fail" for c in checks):
        checks += check_telegram(make_tg(env["TELEGRAM_BOT_TOKEN"], env["TELEGRAM_CHAT_ID"]), send_test)
    else:
        checks.append(Check("warn", "Telegram", "not checked until the settings above are fixed"))
    checks.append(check_llm(ask) if ask else Check("warn", "claude CLI", "not checked (--no-llm)"))
    if points_path:
        checks += check_points(points_path, root)
    else:
        checks.append(Check("warn", "Points file", "not checked; pass --points data/points.json"))
    return checks


def report(checks: list[Check]) -> str:
    marks = {"ok": "[ok]  ", "warn": "[warn]", "fail": "[FAIL]"}
    lines = [f"{marks[c.status]} {c.label}" + (f": {c.detail}" if c.detail else "") for c in checks]
    fails = sum(c.status == "fail" for c in checks)
    warns = sum(c.status == "warn" for c in checks)
    lines += ["", "Ready to run the bot." if not fails else f"{fails} problem(s) to fix before running the bot."]
    if warns:
        lines[-1] += f" {warns} warning(s)."
    return "\n".join(lines)
