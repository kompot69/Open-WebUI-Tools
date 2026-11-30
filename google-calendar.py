"""
title: Google Calendar
description: Просмотр календарей, чтение, создание и удаление событий в Google Календаре.
author: Kompot69, Gemini Hydrogen
funding_url: https://github.com/kompot69/Open-WebUI-Tools
version: 1.0.0
requirements: httpx, pydantic
"""

import json
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import quote

import httpx
from pydantic import BaseModel, Field

try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None  # type: ignore


class Tools:
    class Valves(BaseModel):
        TOKEN_JSON: str = Field(
            default="",
            description="Содержимое файла token.json (с правом calendar). Используется по умолчанию для всех пользователей.",
        )
        DEFAULT_TIMEZONE: str = Field(
            default="",
            description="Часовой пояс по умолчанию (например, Europe/Moscow). Если пусто — берётся автоматически из настроек Google Календаря.",
        )
        DEFAULT_DURATION_MIN: int = Field(
            default=60,
            ge=5,
            le=1440,
            description="Длительность события в минутах по умолчанию, если время окончания не указано.",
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
        TIMEZONE: str = Field(
            default="",
            description="Персональный часовой пояс пользователя (например, Europe/Moscow).",
        )

    def __init__(self):
        self.valves = self.Valves()
        self._token_cache: dict[str, tuple[str, float]] = {}
        self._tz_cache: dict[str, str] = {}

    # ------------------------------------------------------------ auth & http

    def _uv(self, user: Optional[dict], key: str) -> str:
        uv = (user or {}).get("valves")
        if isinstance(uv, dict):
            return str(uv.get(key) or "").strip()
        if uv is not None:
            return str(getattr(uv, key, "") or "").strip()
        return ""

    def _get_raw_token_json(self, user: Optional[dict]) -> str:
        return self._uv(user, "TOKEN_JSON") or (self.valves.TOKEN_JSON or "").strip()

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
        json_body: Optional[dict] = None,
    ) -> dict:
        token = await self._get_access_token(user)
        url = f"https://www.googleapis.com/calendar/v3{path}"
        headers = {"Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient(timeout=self.valves.TIMEOUT) as client:
            resp = await client.request(
                method, url, headers=headers, params=params, json=json_body
            )
            if not resp.is_success:
                hint = ""
                if resp.status_code == 403 and "insufficient" in resp.text.lower():
                    hint = " (Убедитесь, что в token.json добавлен scope https://www.googleapis.com/auth/calendar и включён Google Calendar API.)"
                raise RuntimeError(
                    f"Google Calendar API вернул {resp.status_code}: {resp.text[:300]}{hint}"
                )
            return resp.json() if resp.content else {}

    # ------------------------------------------------------------ calendar & time helpers

    async def _resolve_calendar_id(
        self, calendar_id: str, user: Optional[dict]
    ) -> str:
        val = (calendar_id or "").strip()
        if not val or val.lower() == "primary":
            return "primary"
        if "@" in val:
            return val
        data = await self._request(
            "GET", "/users/me/calendarList", user, params={"maxResults": 100}
        )
        for item in data.get("items") or []:
            if item.get("id") == val:
                return val
        for item in data.get("items") or []:
            if (item.get("summary") or "").strip().lower() == val.lower():
                return item["id"]
        return val

    async def _get_timezone(self, cal_id: str, user: Optional[dict]) -> str:
        explicit = self._uv(user, "TIMEZONE") or (
            self.valves.DEFAULT_TIMEZONE or ""
        ).strip()
        if explicit:
            return explicit
        if cal_id in self._tz_cache:
            return self._tz_cache[cal_id]
        try:
            meta = await self._request(
                "GET", f"/calendars/{quote(cal_id, safe='')}", user
            )
            tz = (meta.get("timeZone") or "").strip()
            if tz:
                self._tz_cache[cal_id] = tz
                return tz
        except Exception:
            pass
        return "UTC"

    @staticmethod
    def _tzinfo(tz_name: str):
        if ZoneInfo is not None and tz_name:
            try:
                return ZoneInfo(tz_name)
            except Exception:
                pass
        return timezone.utc

    @staticmethod
    def _normalize_dt_str(raw: str) -> str:
        s = raw.strip().replace(" ", "T")
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", s):
            return s + ":00"
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}([+-]\d{2}:\d{2}|Z)", s):
            return re.sub(r"(T\d{2}:\d{2})([+-]\d{2}:\d{2}|Z)$", r"\1:00\2", s)
        return s

    def _to_rfc3339_bound(self, raw: str, tz_name: str, end_of_day: bool = False) -> str:
        val = (raw or "").strip()
        tz = self._tzinfo(tz_name)
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", val):
            y, m, d = map(int, val.split("-"))
            dt = (
                datetime(y, m, d, 23, 59, 59, tzinfo=tz)
                if end_of_day
                else datetime(y, m, d, 0, 0, 0, tzinfo=tz)
            )
            return dt.isoformat()

        norm = self._normalize_dt_str(val)
        try:
            dt = datetime.fromisoformat(norm)
        except ValueError as e:
            raise ValueError(
                f"Неверный формат даты/времени '{val}'. Используйте ГГГГ-ММ-ДД или ГГГГ-ММ-ДДTHH:MM:SS ({e})."
            )
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return dt.isoformat()

    def _build_event_times(
        self, start_raw: str, end_raw: str, tz_name: str
    ) -> tuple[dict, dict]:
        s_val = (start_raw or "").strip()
        e_val = (end_raw or "").strip()

        # Событие на весь день (формат YYYY-MM-DD)
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s_val):
            y, m, d = map(int, s_val.split("-"))
            start_d = datetime(y, m, d).date()
            if not e_val:
                end_d = start_d + timedelta(days=1)
            elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", e_val):
                ey, em, ed = map(int, e_val.split("-"))
                end_d = datetime(ey, em, ed).date()
                if end_d <= start_d:
                    end_d = start_d + timedelta(days=1)
            else:
                raise ValueError(
                    "Для события на весь день end_time тоже должен быть в формате ГГГГ-ММ-ДД."
                )
            return {"date": start_d.isoformat()}, {"date": end_d.isoformat()}

        # Событие с конкретным временем
        norm_start = self._normalize_dt_str(s_val)
        try:
            dt_start = datetime.fromisoformat(norm_start)
        except ValueError as e:
            raise ValueError(
                f"Неверный формат start_time '{s_val}'. Используйте ГГГГ-ММ-ДДTHH:MM:SS или ГГГГ-ММ-ДД ({e})."
            )

        if e_val:
            norm_end = self._normalize_dt_str(e_val)
            try:
                dt_end = datetime.fromisoformat(norm_end)
            except ValueError as e:
                raise ValueError(f"Неверный формат end_time '{e_val}': {e}")
        else:
            dt_end = dt_start + timedelta(minutes=self.valves.DEFAULT_DURATION_MIN)

        start_obj: dict[str, str] = {"dateTime": dt_start.isoformat()}
        if dt_start.tzinfo is None:
            start_obj["timeZone"] = tz_name

        end_obj: dict[str, str] = {"dateTime": dt_end.isoformat()}
        if dt_end.tzinfo is None:
            end_obj["timeZone"] = tz_name

        return start_obj, end_obj

    @staticmethod
    def _format_event_when(ev: dict) -> str:
        start = ev.get("start") or {}
        end = ev.get("end") or {}
        if "date" in start:
            s_d = start["date"]
            e_d = end.get("date", "")
            try:
                d1 = datetime.fromisoformat(s_d).date()
                d2 = datetime.fromisoformat(e_d).date() - timedelta(days=1)
                if d2 > d1:
                    return f"{d1.isoformat()} — {d2.isoformat()} (весь день)"
            except Exception:
                pass
            return f"{s_d} (весь день)"

        s_dt = start.get("dateTime", "")
        e_dt = end.get("dateTime", "")
        if s_dt and e_dt and s_dt[:10] == e_dt[:10]:
            return f"{s_dt[:10]} {s_dt[11:16]}–{e_dt[11:16]} ({s_dt[19:] or 'UTC'})"
        return f"{s_dt} — {e_dt}"

    async def _status(self, em, text: str, done: bool = False):
        if em:
            try:
                await em({"type": "status", "data": {"description": text, "done": done}})
            except Exception:
                pass

    # ------------------------------------------------------------ LLM tools

    async def list_calendars(
        self,
        __user__: Optional[dict] = None,
        __event_emitter__=None,
    ) -> str:
        """
        Получить список всех календарей пользователя в Google Calendar (основной, рабочие, семейные и т.д.).
        Используй, когда нужно узнать названия, ID или часовые пояса календарей пользователя.
        :return: Список календарей с их названиями, ID и часовыми поясами.
        """
        try:
            await self._status(__event_emitter__, "Загружаю список календарей...")
            data = await self._request(
                "GET", "/users/me/calendarList", __user__, params={"maxResults": 100}
            )
            items = data.get("items") or []
            await self._status(__event_emitter__, "Календари загружены", done=True)
            if not items:
                return "Календари не найдены."

            lines = []
            for cal in items:
                primary = " [Основной]" if cal.get("primary") else ""
                tz = cal.get("timeZone") or "—"
                lines.append(
                    f"- **{cal.get('summary', 'Без названия')}**{primary} (часовой пояс: {tz}) — id: `{cal.get('id')}`"
                )
            return "Доступные календари:\n" + "\n".join(lines)
        except Exception as e:
            await self._status(__event_emitter__, "Ошибка", done=True)
            return f"Ошибка при получении списка календарей: {e}"

    async def get_events(
        self,
        time_min: str = "",
        time_max: str = "",
        query: str = "",
        calendar_id: str = "primary",
        max_results: int = 25,
        __user__: Optional[dict] = None,
        __event_emitter__=None,
    ) -> str:
        """
        Получить события из Google Календаря за указанный период или по текстовому запросу.
        Используй, когда пользователь спрашивает о расписании, встречах, планах на день/неделю или ищет событие.
        :param time_min: Начало периода в формате ГГГГ-ММ-ДД или ГГГГ-ММ-ДДTHH:MM:SS. Если не указано и нет query — берутся события начиная с сегодняшнего дня.
        :param time_max: Конец периода в формате ГГГГ-ММ-ДД или ГГГГ-ММ-ДДTHH:MM:SS (необязательно).
        :param query: Текстовый поиск по названию и описанию событий (необязательно).
        :param calendar_id: ID календаря или его название (по умолчанию "primary" — основной календарь).
        :param max_results: Максимальное количество событий (от 1 до 100, по умолчанию 25).
        :return: Список событий с датой, временем, описанием, местом и ID.
        """
        try:
            await self._status(__event_emitter__, "Читаю события из Google Календаря...")
            cal_id = await self._resolve_calendar_id(calendar_id, __user__)
            tz_name = await self._get_timezone(cal_id, __user__)
            tz = self._tzinfo(tz_name)

            params: dict[str, Any] = {
                "singleEvents": "true",
                "orderBy": "startTime",
                "maxResults": max(1, min(100, int(max_results))),
            }

            if (time_min or "").strip():
                params["timeMin"] = self._to_rfc3339_bound(
                    time_min, tz_name, end_of_day=False
                )
            elif not (query or "").strip():
                today_start = datetime.now(tz).replace(
                    hour=0, minute=0, second=0, microsecond=0
                )
                params["timeMin"] = today_start.isoformat()

            if (time_max or "").strip():
                params["timeMax"] = self._to_rfc3339_bound(
                    time_max, tz_name, end_of_day=True
                )

            if (query or "").strip():
                params["q"] = query.strip()

            data = await self._request(
                "GET",
                f"/calendars/{quote(cal_id, safe='')}/events",
                __user__,
                params=params,
            )
            items = data.get("items") or []
            await self._status(__event_emitter__, "События получены", done=True)

            if not items:
                return f"Событий не найдено (календарь `{calendar_id}`, часовой пояс {tz_name})."

            lines = []
            for ev in items:
                title = ev.get("summary") or "(Без названия)"
                when = self._format_event_when(ev)
                loc = (ev.get("location") or "").strip()
                desc = (ev.get("description") or "").strip().replace("\n", " ")
                eid = ev.get("id", "")
                link = ev.get("htmlLink", "")

                entry = f"- **{title}** — {when} | id: `{eid}`"
                if loc:
                    entry += f"\n  Место: {loc}"
                if desc:
                    entry += f"\n  Описание: {desc[:180]}"
                if link:
                    entry += f"\n  Ссылка: {link}"
                lines.append(entry)

            return (
                f"События календаря `{calendar_id}` (пояс {tz_name}):\n\n"
                + "\n\n".join(lines)
            )
        except Exception as e:
            await self._status(__event_emitter__, "Ошибка", done=True)
            return f"Ошибка при чтении событий календаря: {e}"

    async def create_event(
        self,
        summary: str,
        start_time: str,
        end_time: str = "",
        description: str = "",
        location: str = "",
        attendees: str = "",
        calendar_id: str = "primary",
        __user__: Optional[dict] = None,
        __event_emitter__=None,
    ) -> str:
        """
        Создать новое событие или встречу в Google Календаре.
        Используй, когда пользователь просит запланировать встречу, добавить событие или напоминание в календарь.
        :param summary: Название события.
        :param start_time: Дата и время начала: "ГГГГ-ММ-ДДTHH:MM:SS" (например "2026-12-05T15:00:00") или "ГГГГ-ММ-ДД" для события на весь день.
        :param end_time: Дата и время окончания в том же формате (необязательно; по умолчанию +60 минут или +1 день).
        :param description: Описание или заметки к событию (необязательно).
        :param location: Место проведения или ссылка на созвон (необязательно).
        :param attendees: Email-адреса участников через запятую, например "ivan@example.com, anna@example.com" (необязательно).
        :param calendar_id: ID календаря или его название (по умолчанию "primary").
        :return: Подтверждение создания события с его временем, ID и ссылкой.
        """
        if not (summary or "").strip():
            return "Нельзя создать событие без названия (summary)."
        if not (start_time or "").strip():
            return "Не указано время начала события (start_time)."

        try:
            await self._status(
                __event_emitter__, f"Создаю событие «{summary.strip()}»..."
            )
            cal_id = await self._resolve_calendar_id(calendar_id, __user__)
            tz_name = await self._get_timezone(cal_id, __user__)
            start_obj, end_obj = self._build_event_times(
                start_time, end_time, tz_name
            )

            payload: dict[str, Any] = {
                "summary": summary.strip(),
                "start": start_obj,
                "end": end_obj,
            }
            if (description or "").strip():
                payload["description"] = description.strip()
            if (location or "").strip():
                payload["location"] = location.strip()
            if (attendees or "").strip():
                emails = [
                    e.strip() for e in attendees.split(",") if "@" in e.strip()
                ]
                if emails:
                    payload["attendees"] = [{"email": em} for em in emails]

            created = await self._request(
                "POST",
                f"/calendars/{quote(cal_id, safe='')}/events",
                __user__,
                json_body=payload,
            )
            await self._status(__event_emitter__, "Событие создано", done=True)

            when = self._format_event_when(created)
            link = created.get("htmlLink")
            link_str = f"\nСсылка: {link}" if link else ""
            return (
                f"Событие создано: **{created.get('summary')}**\n"
                f"Когда: {when} (пояс {tz_name})\n"
                f"ID: `{created.get('id')}`{link_str}"
            )
        except Exception as e:
            await self._status(__event_emitter__, "Ошибка", done=True)
            return f"Ошибка при создании события: {e}"

    async def delete_event(
        self,
        event_id: str,
        calendar_id: str = "primary",
        __user__: Optional[dict] = None,
        __event_emitter__=None,
    ) -> str:
        """
        Удалить событие из Google Календаря по его ID.
        Используй только когда пользователь явно просит удалить или отменить конкретное событие.
        :param event_id: ID события (можно получить через get_events).
        :param calendar_id: ID календаря или его название (по умолчанию "primary").
        :return: Подтверждение удаления события.
        """
        eid = (event_id or "").strip()
        if not eid:
            return "Не указан event_id события."

        try:
            await self._status(__event_emitter__, "Удаляю событие из календаря...")
            cal_id = await self._resolve_calendar_id(calendar_id, __user__)
            await self._request(
                "DELETE",
                f"/calendars/{quote(cal_id, safe='')}/events/{quote(eid, safe='')}",
                __user__,
            )
            await self._status(__event_emitter__, "Событие удалено", done=True)
            return f"Событие `{eid}` удалено из календаря `{calendar_id}`."
        except Exception as e:
            await self._status(__event_emitter__, "Ошибка", done=True)
            return f"Ошибка при удалении события: {e}"
