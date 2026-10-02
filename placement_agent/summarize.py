"""Turns a full JD into a few lines for the Telegram card.

Uses the local `claude` CLI, so it runs on the user's Claude plan with no API key.
If the CLI is missing or fails, falls back to the opening of the JD itself.
"""

import logging
import shutil
import subprocess

logger = logging.getLogger(__name__)

MAX_BRIEF_CHARS = 600

PROMPT = (
    "Summarise the job description below for a student deciding whether to apply. "
    "Write at most 4 short plain-text lines: what the role does day to day, the skills it asks for, "
    "and anything unusual (bond, location, shift, selection rounds). "
    "Use only what the text says. Do not mention pay or deadlines; those are shown separately. "
    "No preamble, no markdown.\n\nJOB DESCRIPTION:\n"
)


def fallback_brief(jd_text: str) -> str:
    text = " ".join(jd_text.split())
    return text if len(text) <= MAX_BRIEF_CHARS else text[:MAX_BRIEF_CHARS].rsplit(" ", 1)[0] + "…"


def summarize(jd_text: str, timeout: int = 120) -> str:
    claude = shutil.which("claude")
    if not claude:
        return fallback_brief(jd_text)
    try:
        result = subprocess.run([claude, "-p", PROMPT + jd_text[:20000]], capture_output=True,
                                text=True, encoding="utf-8", timeout=timeout)
    except (subprocess.SubprocessError, OSError) as exc:
        logger.warning("claude CLI failed, using the JD's opening instead: %s", exc)
        return fallback_brief(jd_text)
    brief = result.stdout.strip()
    if result.returncode != 0 or not brief:
        logger.warning("claude CLI returned nothing usable, using the JD's opening instead")
        return fallback_brief(jd_text)
    return brief[:MAX_BRIEF_CHARS]
