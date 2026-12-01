"""Google カレンダーから1か月分の予定を取ってくる。"""

from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))


def _event_day(ev: dict) -> date | None:
    start = ev.get("start") or {}
    if "date" in start:                       # 終日の予定
        return date.fromisoformat(start["date"])
    if "dateTime" in start:                   # 時刻つきの予定は日本時間の日付で数える
        dt = datetime.fromisoformat(start["dateTime"].replace("Z", "+00:00"))
        return dt.astimezone(JST).date()
    return None


def fetch_month(calendar_ids: list[str], year: int, month: int) -> list[dict]:
    """{"day", "title", "description"} のリストを返す。同期関数なので to_thread で呼ぶこと。"""
    import ical_source

    last = calendar.monthrange(year, month)[1]
    if ical_source.is_configured():
        events = ical_source.fetch(date(year, month, 1), date(year, month, last))
        return [{k: e[k] for k in ("day", "title", "description")} for e in events]

    import calendar_manager

    service = calendar_manager.get_service()
    time_min = datetime(year, month, 1, tzinfo=JST).isoformat()
    time_max = (datetime(year, month, last, tzinfo=JST) + timedelta(days=1)).isoformat()

    out, seen = [], set()
    for cal_id in calendar_ids:
        token = None
        while True:
            resp = service.events().list(
                calendarId=cal_id, timeMin=time_min, timeMax=time_max,
                singleEvents=True, orderBy="startTime", maxResults=2500,
                pageToken=token, timeZone="Asia/Tokyo",
            ).execute()
            for ev in resp.get("items", []):
                if ev.get("status") == "cancelled":
                    continue
                day = _event_day(ev)
                # 前月から続く予定は開始日の月で数える（二重計上を防ぐ）
                if day is None or (day.year, day.month) != (year, month):
                    continue
                # 同じ予定が複数のカレンダーに入っていても1回だけ数える
                key = ev.get("iCalUID", ev.get("id")), day
                if key in seen:
                    continue
                seen.add(key)
                out.append({"day": day, "title": ev.get("summary", ""),
                            "description": ev.get("description", "")})
            token = resp.get("nextPageToken")
            if not token:
                break
    return out
