"""
title: Telegram Sender (Bot API)
description: Send a message to a Telegram chat via Bot API.
author: Kompot69, Qwen 3.8
version: 1.7.0
requirements: httpx
"""

from pydantic import BaseModel, Field
import httpx


class Tools:
    class Valves(BaseModel):
        """Admin settings: bot token and request timeout."""

        BOT_TOKEN: str = Field(default="", description="Telegram Bot Token")
        TIMEOUT: int = Field(
            default=15, ge=3, le=30, description="Request timeout in seconds"
        )

    class UserValves(BaseModel):
        """Per-user settings: destination chat ID."""

        TG_ID: str = Field(default="", description="Telegram chat ID for this user")

    def __init__(self):
        self.valves = self.Valves()
        self.user_valves = self.UserValves()

    # test: send_telegram_message(message='Hello <b>world</b>!')
    async def send_telegram_message(
        self, message: str, chat_id: str = None, parse_mode: str = "HTML", __user__=None
    ) -> str:
        """
        Send a message to a Telegram chat via the Bot API with optional HTML formatting.
        If chat_id is not provided, uses the TG_ID from user settings.

        Supported HTML tags: <b>, <i>, <u>, <s>, <tg-spoiler>, <a href="...">,
        <code>, <pre>, <blockquote>, <blockquote expandable>.

        :param message: The message text (can include HTML tags if parse_mode is HTML)
        :param chat_id: Optional Telegram chat ID. If omitted, uses TG_ID from user settings.
        :param parse_mode: Message parse mode. Use "HTML" for HTML formatting, or "MarkdownV2" for Markdown.
        """
        resolved_chat_id = chat_id or self.user_valves.TG_ID

        if not resolved_chat_id:
            return "Error: chat_id not provided and TG_ID not set in user settings."

        token = self.valves.BOT_TOKEN
        if not token:
            return "Error: BOT_TOKEN not set in tool settings."

        url = f"https://api.telegram.org/bot{token}/sendMessage"

        payload = {
            "chat_id": resolved_chat_id,
            "text": message,
            "parse_mode": parse_mode,
        }

        try:
            async with httpx.AsyncClient(timeout=self.valves.TIMEOUT) as client:
                response = await client.post(url, json=payload)
                if response.status_code == 200:
                    data = response.json()
                    if data.get("ok"):
                        msg_id = data["result"].get("message_id", "?")
                        return f"Message sent to chat {resolved_chat_id} (message_id={msg_id})."
                    else:
                        return (
                            f"Telegram API error: {data.get('description', 'unknown')}"
                        )
                else:
                    return f"HTTP {response.status_code}: {response.text[:200]}"
        except httpx.TimeoutException:
            return "Error: Telegram API request timed out."
        except Exception as e:
            return f"Error sending message: {str(e)}"
