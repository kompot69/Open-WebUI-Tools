"""
title: Google Tasks
description: Просмотр списков задач, чтение, создание и завершение задач в Google Tasks.
author: Kompot69, Gemini Hydrogen
funding_url: https://github.com/kompot69/Open-WebUI-Tools
version: 1.0.0
requirements: httpx, pydantic
"""

import json
import re
import time
from typing import Optional

import httpx
from pydantic import BaseModel, Field


class Tools:
    class Valves(BaseModel):
        TOKEN_JSON: str = Field(
            default="",
            description="Содержимое файла token.json (полученного после OAuth-авторизации). Используется по умолчанию для всех пользователей.",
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
                "В TOKEN_JSON вставлен credentials.json вместо token.json. Сначала выполните одноразовую OAuth-авторизацию и вставьте содержимое token.json."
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
        params: Optional[dict] = None,
        json_body: Optional[dict] = None,
    ) -> dict:
        token = await self._get_access_token(user)
        url = f"https://tasks.googleapis.com/tasks/v1{path}"
        headers = {"Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient(timeout=self.valves.TIMEOUT) as client:
            resp = await client.request(
                method, url, headers=headers, params=params, json=json_body
            )
            if not resp.is_success:
                raise RuntimeError(
                    f"Google Tasks API вернул {resp.status_code}: {resp.text[:300]}"
                )
            return resp.json() if resp.content else {}

    async def _resolve_tasklist_id(self, tasklist: str, user: Optional[dict]) -> str:
        val = (tasklist or "").strip()
        if not val or val == "@default":
            return "@default"
        data = await self._request(
            "GET", "/users/@me/lists", user, params={"maxResults": 100}
        )
        items = data.get("items") or []
        for item in items:
            if item.get("id") == val:
                return val
        for item in items:
            if (item.get("title") or "").strip().lower() == val.lower():
                return item["id"]
        return val

    @staticmethod
    def _normalize_due(due_date: str) -> Optional[str]:
        val = (due_date or "").strip()
        if not val:
            return None
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", val):
            return f"{val}T00:00:00.000Z"
        if re.match(r"^\d{4}-\d{2}-\d{2}T", val):
            return val
        raise ValueError(
            f"Неверный формат даты '{val}'. Используйте ГГГГ-ММ-ДД, например 2026-12-05."
        )

    async def _status(self, em, text: str, done: bool = False):
        if em:
            try:
                await em(
                    {"type": "status", "data": {"description": text, "done": done}}
                )
            except Exception:
                pass

    # ------------------------------------------------------------ LLM tools

    async def list_task_lists(
        self,
        __user__: Optional[dict] = None,
        __event_emitter__=None,
    ) -> str:
        """
        Получить список всех категорий (списков) задач пользователя в Google Tasks.
        Используй, когда нужно узнать, какие списки задач существуют или получить ID нужного списка.
        :return: Список категорий задач с их названиями и ID.
        """
        try:
            await self._status(__event_emitter__, "Загружаю списки Google Задач...")
            data = await self._request(
                "GET", "/users/@me/lists", __user__, params={"maxResults": 100}
            )
            items = data.get("items") or []
            await self._status(__event_emitter__, "Списки загружены", done=True)
            if not items:
                return "Списки задач не найдены."
            lines = [
                f"- **{item.get('title', 'Без названия')}** (id: `{item.get('id')}`)"
                for item in items
            ]
            return "Списки Google Задач:\n" + "\n".join(lines)
        except Exception as e:
            await self._status(__event_emitter__, "Ошибка", done=True)
            return f"Ошибка при получении списков задач: {e}"

    async def get_tasks(
        self,
        tasklist: str = "@default",
        include_completed: bool = False,
        max_results: int = 50,
        __user__: Optional[dict] = None,
        __event_emitter__=None,
    ) -> str:
        """
        Получить задачи из Google Tasks (из основного списка по умолчанию или из указанного списка).
        Используй, когда пользователь просит показать, проверить или найти свои задачи.
        :param tasklist: Название списка задач (например, "Покупки") или его ID. По умолчанию "@default" (основной список).
        :param include_completed: Включать ли уже выполненные задачи (по умолчанию False — только активные).
        :param max_results: Максимальное количество задач (от 1 до 100, по умолчанию 50).
        :return: Отформатированный список задач.
        """
        try:
            await self._status(__event_emitter__, "Получаю задачи из Google Tasks...")
            list_id = await self._resolve_tasklist_id(tasklist, __user__)
            params = {
                "maxResults": max(1, min(100, int(max_results))),
                "showCompleted": "true" if include_completed else "false",
                "showHidden": "true" if include_completed else "false",
            }
            data = await self._request(
                "GET", f"/lists/{list_id}/tasks", __user__, params=params
            )
            items = data.get("items") or []
            await self._status(__event_emitter__, "Задачи получены", done=True)

            if not items:
                return "Задач в этом списке нет."

            lines = []
            for t in items:
                title = t.get("title") or "(Без названия)"
                is_done = t.get("status") == "completed"
                mark = "[x]" if is_done else "[ ]"
                due = (t.get("due") or "")[:10]
                notes = (t.get("notes") or "").strip().replace("\n", " ")
                tid = t.get("id", "")

                line = f"- {mark} **{title}**"
                if due:
                    line += f" (срок: {due})"
                line += f" — id: `{tid}`"
                if notes:
                    line += f"\n  Примечание: {notes[:160]}"
                lines.append(line)

            return f"Задачи (список `{tasklist}`):\n" + "\n".join(lines)
        except Exception as e:
            await self._status(__event_emitter__, "Ошибка", done=True)
            return f"Ошибка при чтении задач: {e}"

    async def create_task(
        self,
        title: str,
        notes: str = "",
        due_date: str = "",
        tasklist: str = "@default",
        __user__: Optional[dict] = None,
        __event_emitter__=None,
    ) -> str:
        """
        Создать новую задачу в Google Tasks.
        Используй, когда пользователь просит добавить, записать или создать задачу или напоминание.
        :param title: Заголовок (название) задачи.
        :param notes: Дополнительное описание или заметка к задаче (необязательно).
        :param due_date: Срок выполнения в формате ГГГГ-ММ-ДД, например "2026-12-05" (необязательно).
        :param tasklist: Название списка задач или его ID. По умолчанию "@default" (основной список).
        :return: Подтверждение создания задачи с её ID.
        """
        if not (title or "").strip():
            return "Нельзя создать задачу без названия."

        try:
            await self._status(__event_emitter__, f"Создаю задачу «{title.strip()}»...")
            list_id = await self._resolve_tasklist_id(tasklist, __user__)
            payload: dict = {"title": title.strip()}
            if (notes or "").strip():
                payload["notes"] = notes.strip()
            due_iso = self._normalize_due(due_date)
            if due_iso:
                payload["due"] = due_iso

            created = await self._request(
                "POST", f"/lists/{list_id}/tasks", __user__, json_body=payload
            )
            await self._status(__event_emitter__, "Задача создана", done=True)

            due_str = f", срок: {created['due'][:10]}" if created.get("due") else ""
            return f"Задача создана: **{created.get('title')}**{due_str} (id: `{created.get('id')}`)"
        except Exception as e:
            await self._status(__event_emitter__, "Ошибка", done=True)
            return f"Ошибка при создании задачи: {e}"

    async def complete_task(
        self,
        task_id: str,
        tasklist: str = "@default",
        __user__: Optional[dict] = None,
        __event_emitter__=None,
    ) -> str:
        """
        Отметить задачу в Google Tasks как выполненную.
        Используй, когда пользователь просит закрыть или отметить выполненной существующую задачу.
        :param task_id: ID задачи (можно получить через get_tasks).
        :param tasklist: Название списка задач или его ID (по умолчанию "@default").
        :return: Подтверждение выполнения задачи.
        """
        if not (task_id or "").strip():
            return "Не указан task_id задачи."

        try:
            await self._status(__event_emitter__, "Отмечаю задачу выполненной...")
            list_id = await self._resolve_tasklist_id(tasklist, __user__)
            updated = await self._request(
                "PATCH",
                f"/lists/{list_id}/tasks/{task_id.strip()}",
                __user__,
                json_body={"status": "completed"},
            )
            await self._status(__event_emitter__, "Готово", done=True)
            return f"Задача отмечена выполненной: **{updated.get('title', task_id)}**"
        except Exception as e:
            await self._status(__event_emitter__, "Ошибка", done=True)
            return f"Ошибка при обновлении задачи: {e}"
