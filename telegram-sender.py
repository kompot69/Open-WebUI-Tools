"""
title: Telegram Sender (Bot API)
description: Send a message to a Telegram chat via Bot API.
author: Kompot69, Qwen 3.8
funding_url: https://github.com/kompot69/Open-WebUI-Tools
version: 1.8.0
requirements: httpx, pydantic
"""

import re
from typing import Optional

import httpx
from pydantic import BaseModel, Field


class Tools:
    class Valves(BaseModel):
        """Admin settings: bot token, fallback chat ID and request timeout."""

        BOT_TOKEN: str = Field(
            default="",
            description="Telegram Bot Token from @BotFather",
        )
        DEFAULT_CHAT_ID: str = Field(
            default="",
            description="Optional fallback Telegram chat ID if user TG_ID is not set",
        )
        TIMEOUT: int = Field(
            default=15,
            ge=3,
            le=60,
            description="Request timeout in seconds",
        )

    class UserValves(BaseModel):
        """Per-user settings: destination chat ID."""

        TG_ID: str = Field(
            default="",
            description="Telegram chat ID for this user",
        )

    def __init__(self):
        self.valves = self.Valves()
        self.user_valves = self.UserValves()

    def _get_user_tg_id(self, user: Optional[dict]) -> str:
        uv = (user or {}).get("valves")
        val = None
        if isinstance(uv, dict):
            val = uv.get("TG_ID")
        elif uv is not None:
            val = getattr(uv, "TG_ID", None)
        if val is None:
            val = getattr(self.user_valves, "TG_ID", "")
        return str(val or "").strip()

    @staticmethod
    def _normalize_chat_id(raw_id: str):
        cleaned = str(raw_id).strip()
        if re.fullmatch(r"-?\d+", cleaned):
            return int(cleaned)
        return cleaned

    @staticmethod
    def _normalize_parse_mode(parse_mode: Optional[str]) -> Optional[str]:
        if not parse_mode:
            return None
        val = str(parse_mode).strip()
        mapping = {
            "html": "HTML",
            "markdownv2": "MarkdownV2",
            "markdown": "Markdown",
            "none": None,
            "plain": None,
            "text": None,
        }
        return mapping.get(val.lower(), val)

    @staticmethod
    def _split_text(text: str, limit: int = 4000) -> list[str]:
        if len(text) <= limit:
            return [text]
        chunks = []
        rest = text
        while len(rest) > limit:
            cut = rest.rfind("\n", 0, limit)
            if cut < limit // 2:
                cut = rest.rfind(" ", 0, limit)
            if cut < limit // 2:
                cut = limit
            chunks.append(rest[:cut])
            rest = rest[cut:].lstrip("\n")
        if rest:
            chunks.append(rest)
        return chunks

    async def _status(self, em, text: str, done: bool = False):
        if em:
            try:
                await em({"type": "status", "data": {"description": text, "done": done}})
            except Exception:
                pass

    # test: send_telegram_message(message='Hello <b>world</b>!')
    async def send_telegram_message(
        self,
        message: str,
        chat_id: Optional[str] = None,
        parse_mode: Optional[str] = "HTML",
        __user__: Optional[dict] = None,
        __event_emitter__=None,
    ) -> str:
        """
        Send a message to a Telegram chat via the Bot API with optional formatting.
        Use when the user asks to send, forward, or notify something in Telegram.
        Do not use for general chat replies unless the user explicitly wants a Telegram message sent.

        Supported HTML tags: <b>, <i>, <u>, <s>, <tg-spoiler>, <a href="...">,
        <code>, <pre>, <blockquote>, <blockquote expandable>.

        :param message: The message text (can include HTML tags if parse_mode is HTML)
        :param chat_id: Optional Telegram chat ID or @username. If omitted, uses TG_ID from user settings.
        :param parse_mode: Message parse mode: "HTML", "MarkdownV2", "Markdown", or empty for plain text.
        """
        if not (message or "").strip():
            return "Error: message text is empty."

        raw_chat_id = (
            str(chat_id).strip()
            if chat_id is not None and str(chat_id).strip()
            else (
                self._get_user_tg_id(__user__)
                or (self.valves.DEFAULT_CHAT_ID or "").strip()
            )
        )
        if not raw_chat_id:
            return "Error: chat_id not provided and TG_ID not set in user settings."

        token = (self.valves.BOT_TOKEN or "").strip()
        if not token:
            return "Error: BOT_TOKEN not set in tool settings."

        resolved_chat_id = self._normalize_chat_id(raw_chat_id)
        mode = self._normalize_parse_mode(parse_mode)
        chunks = self._split_text(message)
        url = f"https://api.telegram.org/bot{token}/sendMessage"

        await self._status(__event_emitter__, "Sending Telegram message...")
        sent_ids = []
        fallback_plain = False

        try:
            async with httpx.AsyncClient(timeout=self.valves.TIMEOUT) as client:
                for chunk in chunks:
                    payload = {
                        "chat_id": resolved_chat_id,
                        "text": chunk,
                    }
                    if mode:
                        payload["parse_mode"] = mode

                    response = await client.post(url, json=payload)
                    try:
                        data = response.json()
                    except Exception:
                        data = {}

                    # Fallback to plain text if Telegram rejects malformed HTML/Markdown entities
                    if (
                        not (response.status_code == 200 and data.get("ok"))
                        and mode
                        and "can't parse entities" in str(data.get("description", "")).lower()
                    ):
                        payload.pop("parse_mode", None)
                        response = await client.post(url, json=payload)
                        try:
                            data = response.json()
                        except Exception:
                            data = {}
                        fallback_plain = True

                    if response.status_code == 200 and data.get("ok"):
                        msg_id = (data.get("result") or {}).get("message_id", "?")
                        sent_ids.append(str(msg_id))
                    else:
                        desc = data.get("description") or response.text[:200]
                        await self._status(__event_emitter__, "Telegram send failed", done=True)
                        return f"Telegram API error (HTTP {response.status_code}): {desc}"

            await self._status(__event_emitter__, "Message sent", done=True)
            note = " (sent as plain text due to formatting syntax)" if fallback_plain else ""
            return f"Message sent to chat {resolved_chat_id} (message_id={', '.join(sent_ids)}){note}."
        except httpx.TimeoutException:
            await self._status(__event_emitter__, "Timeout", done=True)
            return "Error: Telegram API request timed out."
        except Exception as e:
            await self._status(__event_emitter__, "Error", done=True)
            return f"Error sending message: {e}"
