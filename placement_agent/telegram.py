"""Telegram Bot API client -- no SDK, just plain requests calls."""

import logging

import requests

logger = logging.getLogger(__name__)

TELEGRAM_MAX_CHARS = 4000  # Telegram's hard limit is 4096; leave headroom


class Telegram:
    def __init__(self, token: str, chat_id: str):
        self.token = token
        self.chat_id = str(chat_id)

    def _post(self, method: str, payload: dict, timeout: int = 15) -> dict | None:
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        try:
            resp = requests.post(url, json=payload, timeout=timeout)
        except requests.RequestException as exc:
            # The message can contain the request URL, and the URL contains the token.
            logger.error("Telegram %s raised: %s", method, str(exc).replace(self.token, "<token>"))
            return None
        if resp.status_code != 200:
            logger.error("Telegram %s failed: %s %s", method, resp.status_code, resp.text)
            return None
        return resp.json().get("result")

    def get_me(self) -> dict | None:
        """The bot's own account, if the token works. Read-only."""
        return self._post("getMe", {})

    def get_chat(self) -> dict | None:
        """The owner's chat, if the bot can reach it (the owner must have messaged the bot once). Read-only."""
        return self._post("getChat", {"chat_id": self.chat_id})

    def send_message(self, text: str, keyboard: dict | None = None) -> int | None:
        """Send an HTML message. Returns the message id, or None if it failed."""
        payload = {"chat_id": self.chat_id, "text": text[:TELEGRAM_MAX_CHARS],
                   "parse_mode": "HTML", "disable_web_page_preview": True}
        if keyboard:
            payload["reply_markup"] = keyboard
        result = self._post("sendMessage", payload)
        return result["message_id"] if result else None

    def edit_message(self, message_id: int, text: str, keyboard: dict | None = None) -> bool:
        payload = {"chat_id": self.chat_id, "message_id": message_id,
                   "text": text[:TELEGRAM_MAX_CHARS], "parse_mode": "HTML",
                   "disable_web_page_preview": True,
                   "reply_markup": keyboard or {"inline_keyboard": []}}
        return self._post("editMessageText", payload) is not None

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        self._post("answerCallbackQuery", {"callback_query_id": callback_id, "text": text})

    def get_updates(self, offset: int | None = None, timeout: int = 25) -> list[dict]:
        payload = {"timeout": timeout, "allowed_updates": ["callback_query", "message"]}
        if offset is not None:
            payload["offset"] = offset
        return self._post("getUpdates", payload, timeout=timeout + 10) or []


def keyboard(rows: list[list[tuple[str, str]]]) -> dict:
    """rows is a list of button rows, each a list of (label, callback_data) pairs."""
    return {"inline_keyboard": [[{"text": label, "callback_data": data} for label, data in row]
                                for row in rows]}
