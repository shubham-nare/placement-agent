"""Turns a full JD into a few lines for the Telegram card.

Uses the local `claude` CLI, so it runs on the user's Claude plan with no API key.
If the CLI is missing or fails, falls back to the opening of the JD itself.
"""

import logging

from .llm import LLMError, ask_claude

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
    try:
        brief = ask_claude(PROMPT + jd_text[:20000], timeout)
    except LLMError as exc:
        logger.warning("No LLM summary (%s); using the JD's opening instead", exc)
        return fallback_brief(jd_text)
    return brief[:MAX_BRIEF_CHARS]
