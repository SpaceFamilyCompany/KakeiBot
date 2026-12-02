#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Google Calendar 管理モジュール
サービスアカウントがあればそれを使う。無ければ、Googleログイン（token.pickle）で読み書きする。
"""

import os
import json
import logging
import pickle
from pathlib import Path
from datetime import datetime, timedelta, timezone

logger = logging.getLogger("kakeibo")

GOOGLE_SA_JSON        = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "")
PERSONAL_CALENDAR_ID  = os.getenv("PERSONAL_CALENDAR_ID", "primary")
SHOP_CALENDAR_ID      = os.getenv("SHOP_CALENDAR_ID", "")

JST = timezone(timedelta(hours=9))

_service = None


# テストでは KAKEIBO_TOKEN_PATH で、本物のログイン情報を使わないようにする
TOKEN_PATH = Path(os.getenv("KAKEIBO_TOKEN_PATH") or Path(__file__).resolve().parent / "token.pickle")
WRITE_SCOPES = {"https://www.googleapis.com/auth/calendar",
                "https://www.googleapis.com/auth/calendar.events"}


def _login_credentials():
    """予定を書き込めるGoogleログイン。無ければ None。"""
    try:
        with open(TOKEN_PATH, "rb") as f:
            creds = pickle.load(f)
        return creds if WRITE_SCOPES & set(creds.scopes or []) else None
    except Exception:
        return None


def uses_login() -> bool:
    return not GOOGLE_SA_JSON and _login_credentials() is not None


def _available() -> bool:
    return bool(GOOGLE_SA_JSON) or uses_login()


def is_available() -> bool:
    """サービスアカウントが設定されていれば True"""
    return _available()


def get_service():
    global _service
    if _service:
        return _service
    if not _available():
        raise RuntimeError("Googleカレンダーが未設定です")
    from googleapiclient.discovery import build
    if not GOOGLE_SA_JSON:
        _service = build("calendar", "v3", credentials=_login_credentials(), cache_discovery=False)
        return _service
    from google.oauth2 import service_account
    sa = json.loads(GOOGLE_SA_JSON)
    creds = service_account.Credentials.from_service_account_info(
        sa, scopes=["https://www.googleapis.com/auth/calendar"]
    )
    _service = build("calendar", "v3", credentials=creds)
    return _service


def add_event(calendar_id: str, title: str, start_dt: datetime,
              end_dt: datetime = None, description: str = "",
              reminder_minutes: int = 30, all_day: bool = False) -> dict:
    """予定を追加する"""
    if not _available():
        raise RuntimeError("カレンダー未設定")

    if end_dt is None:
        end_dt = start_dt + timedelta(hours=1)

    # JSTに変換
    if start_dt.tzinfo is None:
        start_dt = start_dt.replace(tzinfo=JST)
    if end_dt.tzinfo is None:
        end_dt = end_dt.replace(tzinfo=JST)

    event = {
        "summary": title,
        "description": description,
        "start": {"dateTime": start_dt.isoformat(), "timeZone": "Asia/Tokyo"},
        "end":   {"dateTime": end_dt.isoformat(),   "timeZone": "Asia/Tokyo"},
        "reminders": {
            "useDefault": False,
            "overrides": [{"method": "popup", "minutes": reminder_minutes}]
        },
    }

    if all_day:                     # 終わりの日は含まない
        day = start_dt.date()
        event["start"] = {"date": day.isoformat()}
        event["end"]   = {"date": (day + timedelta(days=1)).isoformat()}

    service = get_service()
    result = service.events().insert(calendarId=calendar_id, body=event).execute()
    logger.info(f"🗓️ 予定追加: {title} {start_dt.strftime('%Y-%m-%d' if all_day else '%Y-%m-%d %H:%M')}")
    return result


def delete_event(calendar_id: str, event_id: str) -> bool:
    """予定を削除する"""
    if not _available():
        return False
    try:
        get_service().events().delete(calendarId=calendar_id, eventId=event_id).execute()
        return True
    except Exception as e:
        logger.error(f"カレンダー削除失敗: {e}")
        return False


def _to_event(item: dict, calendar_id: str) -> dict:
    start = item.get("start", {})
    return {
        "id": item.get("id"), "title": item.get("summary", "無題"),
        "start": start.get("dateTime") or start.get("date", ""),
        "calendar_id": calendar_id,
        "description": item.get("description", ""),
    }


def _list_events(calendar_id: str, time_min: datetime, time_max: datetime) -> list:
    result = get_service().events().list(
        calendarId=calendar_id,
        timeMin=time_min.isoformat(), timeMax=time_max.isoformat(),
        singleEvents=True, orderBy="startTime",
    ).execute()
    return [_to_event(e, calendar_id) for e in result.get("items", [])]


def get_events(calendar_id: str, days: int = 7) -> list:
    """1つのカレンダーの予定を取得する。失敗したら例外を出す（「予定なし」と区別するため）。"""
    now = datetime.now(JST)
    return _list_events(calendar_id, now, now + timedelta(days=days))


def get_upcoming_events(calendar_ids: list, days: int = 7) -> list:
    """今後の予定を取得する"""
    if not _available():
        return []
    events = []
    for cal_id in calendar_ids:
        try:
            events.extend(get_events(cal_id, days))
        except Exception as ex:
            logger.warning(f"カレンダー取得失敗 {cal_id}: {ex}")
    events.sort(key=lambda x: x["start"])
    return events


def get_upcoming_for_reminder(calendar_ids: list, minutes_ahead: int = 30) -> list:
    """約 minutes_ahead 分後に始まる予定を取得する（終日の予定と、開始済みの予定は除く）"""
    if not _available():
        return []
    target = datetime.now(JST) + timedelta(minutes=minutes_ahead)
    window_start, window_end = target - timedelta(minutes=1), target + timedelta(minutes=1)
    upcoming = []
    for cal_id in calendar_ids:
        try:
            for event in _list_events(cal_id, window_start, window_end):
                if "T" not in event["start"]:
                    continue
                start = datetime.fromisoformat(event["start"].replace("Z", "+00:00"))
                if window_start <= start <= window_end:
                    upcoming.append(event)
        except Exception as ex:
            logger.warning(f"リマインダー確認失敗 {cal_id}: {ex}")
    return upcoming


def format_event(event: dict) -> str:
    """予定を表示用テキストに変換"""
    try:
        dt = datetime.fromisoformat(event["start"])
        if dt.tzinfo:
            dt = dt.astimezone(JST)
        time_str = dt.strftime("%m/%d %H:%M")
    except Exception:
        time_str = event["start"]
    return f"🗓️ {time_str}　{event['title']}"


def format_events_list(events: list, calendar_name: str = "予定", days: int = 7) -> str:
    """予定リストを表示用テキストに変換"""
    lines = [f"🗓️ **{calendar_name}（今後{days}日間）**\n"]
    if not events:
        lines.append("予定はありません。")
    else:
        for e in events:
            lines.append(format_event(e))
    return "\n".join(lines)
