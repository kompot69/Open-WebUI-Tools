"""
title: Google Mail Reader
description: Поиск и чтение писем, цепочек переписки и ярлыков в Gmail (только чтение).
author: Kompot69, Gemini Hydrogen
funding_url: https://github.com/kompot69/Open-WebUI-Tools
version: 1.0.0
requirements: httpx, pydantic
"""

import asyncio
import base64
import html
import json
import re
import time
from typing import Any, Optional

import httpx
from pydantic import BaseModel, Field


class Tools:
    class Valves(BaseModel):
        TOKEN_JSON: str = Field(
            default="",
            description="Содержимое файла token.json (с правом gmail.readonly). Используется по умолчанию для всех пользователей.",
        )
        MAX_BODY_CHARS: int = Field(
            default=12000,
            ge=1000,
            le=100000,
            description="Максимальная длина текста одного письма в символах (защита от переполнения контекста).",
        )
        TIMEOUT: int = Field(
            default=15,
            ge=3,
            le=60,
            description="Таймаут HTTP-запросов к Google API (в секундах).",
        )

    class UserValves(BaseModel):
        TOKEN_JSON: str = Field(
            default="",
            description="Персональный token.json пользователя (если задан, имеет приоритет над общим TOKEN_JSON).",
        )

    def __init__(self):
        self.valves = self.Valves()
        self._token_cache: dict[str, tuple[str, float]] = {}

    # ------------------------------------------------------------ auth & http

    def _get_raw_token_json(self, user: Optional[dict]) -> str:
        uv = (user or {}).get("valves")
        user_tok = ""
        if isinstance(uv, dict):
            user_tok = str(uv.get("TOKEN_JSON") or "").strip()
        elif uv is not None:
            user_tok = str(getattr(uv, "TOKEN_JSON", "") or "").strip()
        return user_tok or (self.valves.TOKEN_JSON or "").strip()

    async def _get_access_token(self, user: Optional[dict]) -> str:
        raw = self._get_raw_token_json(user)
        if not raw:
            raise ValueError(
                "Не задан TOKEN_JSON. Вставьте содержимое token.json в настройки инструмента (Valves или UserValves)."
            )

        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            raise ValueError(f"Некорректный JSON в TOKEN_JSON: {e}")

        if "installed" in data or "web" in data:
            raise ValueError(
                "В TOKEN_JSON вставлен credentials.json вместо token.json. Сначала выполните OAuth-авторизацию и вставьте token.json."
            )

        refresh_token = data.get("refresh_token")
        client_id = data.get("client_id")
        client_secret = data.get("client_secret")
        token_uri = data.get("token_uri") or "https://oauth2.googleapis.com/token"

        if not (refresh_token and client_id and client_secret):
            raise ValueError(
                "В token.json отсутствуют обязательные поля (refresh_token, client_id или client_secret)."
            )

        cached = self._token_cache.get(refresh_token)
        if cached and time.time() < cached[1]:
            return cached[0]

        async with httpx.AsyncClient(timeout=self.valves.TIMEOUT) as client:
            resp = await client.post(
                token_uri,
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                },
            )
            if not resp.is_success:
                raise RuntimeError(
                    f"Ошибка обновления токена Google ({resp.status_code}): {resp.text[:300]}"
                )
            tok_data = resp.json()
            access_token = tok_data["access_token"]
            expires_in = int(tok_data.get("expires_in", 3600))
            self._token_cache[refresh_token] = (
                access_token,
                time.time() + max(60, expires_in - 60),
            )
            return access_token

    async def _request(
        self,
        method: str,
        path: str,
        user: Optional[dict],
        params: Any = None,
    ) -> dict:
        token = await self._get_access_token(user)
        url = f"https://gmail.googleapis.com/gmail/v1/users/me{path}"
        headers = {"Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient(timeout=self.valves.TIMEOUT) as client:
            resp = await client.request(method, url, headers=headers, params=params)
            if not resp.is_success:
                hint = ""
                if resp.status_code == 403 and "insufficient" in resp.text.lower():
                    hint = " (Убедитесь, что в token.json добавлен scope https://www.googleapis.com/auth/gmail.readonly и в Google Cloud включён Gmail API.)"
                raise RuntimeError(
                    f"Gmail API вернул {resp.status_code}: {resp.text[:300]}{hint}"
                )
            return resp.json() if resp.content else {}

    # ------------------------------------------------------------ mime helpers

    @staticmethod
    def _headers_map(payload: dict) -> dict[str, str]:
        out: dict[str, str] = {}
        for h in (payload or {}).get("headers") or []:
            name = (h.get("name") or "").lower()
            if name and name not in out:
                out[name] = h.get("value") or ""
        return out

    @staticmethod
    def _decode_b64(data: str) -> str:
        if not data:
            return ""
        padded = data + "=" * (-len(data) % 4)
        try:
            return base64.urlsafe_b64decode(padded.encode("ascii")).decode(
                "utf-8", errors="replace"
            )
        except Exception:
            return ""

    @staticmethod
    def _html_to_text(raw_html: str) -> str:
        text = re.sub(
            r"<(style|script)[^>]*>.*?</\1>", " ", raw_html, flags=re.S | re.I
        )
        text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
        text = re.sub(r"</(p|div|tr|li|h[1-6])>", "\n", text, flags=re.I)
        text = re.sub(r"<[^>]+>", " ", text)
        text = html.unescape(text)
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()

    @classmethod
    def _parse_payload(cls, payload: dict) -> tuple[str, list[str]]:
        plain_parts: list[str] = []
        html_parts: list[str] = []
        attachments: list[str] = []

        def walk(part: dict):
            if not part:
                return
            mime = (part.get("mimeType") or "").lower()
            filename = (part.get("filename") or "").strip()
            body = part.get("body") or {}
            data = body.get("data") or ""

            if filename:
                size = body.get("size")
                size_str = f" ({size} B)" if isinstance(size, int) else ""
                attachments.append(f"{filename}{size_str}")

            if mime == "text/plain" and data and not filename:
                decoded = cls._decode_b64(data).strip()
                if decoded:
                    plain_parts.append(decoded)
            elif mime == "text/html" and data and not filename:
                decoded = cls._decode_b64(data).strip()
                if decoded:
                    html_parts.append(decoded)

            for sub in part.get("parts") or []:
                walk(sub)

        walk(payload)

        if plain_parts:
            text = "\n\n".join(plain_parts)
        elif html_parts:
            text = cls._html_to_text("\n\n".join(html_parts))
        else:
            text = ""

        return text, attachments

    def _format_full_message(self, msg: dict, max_chars: int) -> str:
        payload = msg.get("payload") or {}
        headers = self._headers_map(payload)
        labels = msg.get("labelIds") or []
        body_text, attachments = self._parse_payload(payload)

        if not body_text:
            body_text = html.unescape(msg.get("snippet") or "(Текст письма пуст)")

        truncated = False
        if len(body_text) > max_chars:
            body_text = body_text[:max_chars]
            truncated = True

        lines = [
            f"**Тема:** {headers.get('subject') or '(Без темы)'}",
            f"**От:** {headers.get('from') or '—'}",
            f"**Кому:** {headers.get('to') or '—'}",
        ]
        if headers.get("cc"):
            lines.append(f"**Копия:** {headers['cc']}")
        lines.extend(
            [
                f"**Дата:** {headers.get('date') or '—'}",
                f"**ID письма:** `{msg.get('id')}` | **ID цепочки:** `{msg.get('threadId')}`",
            ]
        )
        if labels:
            lines.append(f"**Ярлыки:** {', '.join(labels)}")
        if attachments:
            lines.append(f"**Вложения:** {', '.join(attachments)}")

        lines.append("\n---\n" + body_text)
        if truncated:
            lines.append(f"\n...[Текст обрезан до {max_chars} символов]")
        return "\n".join(lines)

    async def _status(self, em, text: str, done: bool = False):
        if em:
            try:
                await em({"type": "status", "data": {"description": text, "done": done}})
            except Exception:
                pass

    # ------------------------------------------------------------ LLM tools

    async def search_messages(
        self,
        query: str = "is:unread",
        max_results: int = 10,
        __user__: Optional[dict] = None,
        __event_emitter__=None,
    ) -> str:
        """
        Найти письма в Gmail по поисковому запросу и вернуть их заголовки, отправителей, даты, фрагменты и ID.
        Используй, когда пользователь просит проверить почту, показать непрочитанные или найти письма.
        Поддерживает стандартные операторы поиска Gmail: "is:unread", "in:inbox", "from:name@example.com",
        "subject:счёт", "has:attachment", "newer_than:7d". Для вывода последних входящих передай query="in:inbox".
        :param query: Поисковый запрос Gmail (по умолчанию "is:unread").
        :param max_results: Максимальное количество писем (от 1 до 30, по умолчанию 10).
        :return: Список найденных писем с их ID для дальнейшего чтения через read_message.
        """
        try:
            limit = max(1, min(30, int(max_results)))
            q = (query or "").strip()
            await self._status(__event_emitter__, f"Ищу письма в Gmail ({q or 'все'})...")

            params: dict[str, Any] = {"maxResults": limit}
            if q:
                params["q"] = q

            listing = await self._request("GET", "/messages", __user__, params=params)
            stubs = listing.get("messages") or []
            if not stubs:
                await self._status(__event_emitter__, "Письма не найдены", done=True)
                return f"По запросу `{q or 'все письма'}` ничего не найдено."

            sem = asyncio.Semaphore(6)
            meta_params = [
                ("format", "metadata"),
                ("metadataHeaders", "From"),
                ("metadataHeaders", "Subject"),
                ("metadataHeaders", "Date"),
            ]

            async def fetch_meta(stub: dict):
                async with sem:
                    return await self._request(
                        "GET", f"/messages/{stub['id']}", __user__, params=meta_params
                    )

            details = await asyncio.gather(
                *(fetch_meta(s) for s in stubs), return_exceptions=True
            )
            await self._status(__event_emitter__, "Список писем загружен", done=True)

            lines = []
            for stub, item in zip(stubs, details):
                if isinstance(item, Exception):
                    lines.append(f"- ID `{stub['id']}`: не удалось загрузить ({item})")
                    continue
                headers = self._headers_map(item.get("payload") or {})
                labels = item.get("labelIds") or []
                unread = "[НЕПРОЧИТАНО] " if "UNREAD" in labels else ""
                subj = headers.get("subject") or "(Без темы)"
                sender = headers.get("from") or "Неизвестный отправитель"
                date = headers.get("date") or ""
                snippet = html.unescape(item.get("snippet") or "").strip()

                entry = (
                    f"- {unread}**{subj}**\n"
                    f"  От: {sender} | Дата: {date}\n"
                    f"  ID: `{item.get('id')}` | Thread ID: `{item.get('threadId')}`"
                )
                if snippet:
                    entry += f"\n  Фрагмент: {snippet[:180]}"
                lines.append(entry)

            return f"Найденные письма (запрос: `{q or 'все'}`):\n\n" + "\n\n".join(lines)
        except Exception as e:
            await self._status(__event_emitter__, "Ошибка", done=True)
            return f"Ошибка при поиске писем: {e}"

    async def read_message(
        self,
        message_id: str,
        __user__: Optional[dict] = None,
        __event_emitter__=None,
    ) -> str:
        """
        Прочитать полный текст конкретного письма в Gmail по его ID.
        Используй после search_messages, когда нужно прочитать содержимое выбранного письма.
        :param message_id: Идентификатор письма (ID), полученный из search_messages.
        :return: Заголовки, список вложений и полный текст письма.
        """
        mid = (message_id or "").strip()
        if not mid:
            return "Не указан message_id письма."

        try:
            await self._status(__event_emitter__, "Загружаю текст письма...")
            msg = await self._request(
                "GET", f"/messages/{mid}", __user__, params={"format": "full"}
            )
            await self._status(__event_emitter__, "Письмо загружено", done=True)
            return self._format_full_message(msg, self.valves.MAX_BODY_CHARS)
        except Exception as e:
            await self._status(__event_emitter__, "Ошибка", done=True)
            return f"Ошибка при чтении письма `{mid}`: {e}"

    async def read_thread(
        self,
        thread_id: str,
        __user__: Optional[dict] = None,
        __event_emitter__=None,
    ) -> str:
        """
        Прочитать всю цепочку переписки (все сообщения в треде) в Gmail по thread_id.
        Используй, когда нужно увидеть историю переписки по теме целиком.
        :param thread_id: Идентификатор цепочки (Thread ID), полученный из search_messages или read_message.
        :return: Все письма цепочки в хронологическом порядке.
        """
        tid = (thread_id or "").strip()
        if not tid:
            return "Не указан thread_id цепочки."

        try:
            await self._status(__event_emitter__, "Загружаю цепочку переписки...")
            thread = await self._request(
                "GET", f"/threads/{tid}", __user__, params={"format": "full"}
            )
            messages = thread.get("messages") or []
            await self._status(__event_emitter__, "Цепочка загружена", done=True)

            if not messages:
                return f"В цепочке `{tid}` нет сообщений."

            per_msg_limit = max(
                1000, self.valves.MAX_BODY_CHARS // max(1, len(messages))
            )
            parts = []
            for idx, msg in enumerate(messages, 1):
                parts.append(
                    f"### Сообщение {idx} из {len(messages)}\n"
                    + self._format_full_message(msg, per_msg_limit)
                )
            return "\n\n====================\n\n".join(parts)
        except Exception as e:
            await self._status(__event_emitter__, "Ошибка", done=True)
            return f"Ошибка при чтении цепочки `{tid}`: {e}"

    async def list_labels(
        self,
        __user__: Optional[dict] = None,
        __event_emitter__=None,
    ) -> str:
        """
        Получить список всех ярлыков (папок и категорий) в почтовом ящике Gmail.
        Используй, когда нужно узнать, какие папки/ярлыки есть в ящике, чтобы фильтровать по ним в search_messages (например, label:ИмяЯрлыка).
        :return: Список ярлыков Gmail.
        """
        try:
            await self._status(__event_emitter__, "Загружаю ярлыки Gmail...")
            data = await self._request("GET", "/labels", __user__)
            labels = data.get("labels") or []
            await self._status(__event_emitter__, "Ярлыки загружены", done=True)

            if not labels:
                return "Ярлыки не найдены."

            user_labels = []
            sys_labels = []
            for lb in labels:
                entry = f"- **{lb.get('name')}** (`{lb.get('id')}`)"
                if lb.get("type") == "user":
                    user_labels.append(entry)
                else:
                    sys_labels.append(entry)

            out = []
            if user_labels:
                out.append("**Пользовательские ярлыки:**\n" + "\n".join(sorted(user_labels)))
            if sys_labels:
                out.append("**Системные ярлыки:**\n" + "\n".join(sorted(sys_labels)))
            return "\n\n".join(out)
        except Exception as e:
            await self._status(__event_emitter__, "Ошибка", done=True)
            return f"Ошибка при получении ярлыков Gmail: {e}"
