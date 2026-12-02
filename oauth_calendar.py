"""
oauth_calendar.py
本番のBotと同じ方法（token.pickle）で、Googleカレンダーの予定を読む。読み取り専用。

token.pickle は、Googleにログインしたときに作られる鍵。ほかの人に渡したり、GitHubに上げたりしない。
エラーの文には、鍵やURLを入れない。
"""

import logging
import os
import pickle
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

logger = logging.getLogger("kakeibo")

JST        = timezone(timedelta(hours=9))
TOKEN_PATH = Path(__file__).resolve().parent / "token.pickle"


class OAuthCalendarError(Exception):
    """利用者にそのまま見せるエラー（鍵やURLは入れない）"""


def is_available() -> bool:
    return TOKEN_PATH.exists()


def calendar_ids() -> list[str]:
    """読むカレンダー。初期値は、ログインしたアカウントのメインのカレンダー（primary）。"""
    ids = os.getenv("CALENDAR_OAUTH_IDS", "primary").replace(",", " ").split()
    return ids or ["primary"]


def _save_token(creds) -> None:
    tmp = TOKEN_PATH.with_suffix(".tmp")
    with open(tmp, "wb") as f:
        pickle.dump(creds, f)
    tmp.replace(TOKEN_PATH)


def _service():
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build

    try:
        with open(TOKEN_PATH, "rb") as f:
            creds = pickle.load(f)
    except Exception as e:
        raise OAuthCalendarError(f"Googleのログイン情報（token.pickle）を読めません（{type(e).__name__}）。") from None
    try:
        if not creds.valid:
            if not (creds.expired and creds.refresh_token):
                raise OAuthCalendarError("Googleのログインが切れています。もう一度ログインしてください。")
            creds.refresh(Request())
            _save_token(creds)
    except RefreshError:
        raise OAuthCalendarError("Googleのログインが切れています。もう一度ログインしてください。") from None
    except OAuthCalendarError:
        raise
    except Exception as e:
        raise OAuthCalendarError(f"Googleのログインを更新できませんでした（{type(e).__name__}）。") from None
    return build("calendar", "v3", credentials=creds, cache_discovery=False)


def _to_event(item: dict) -> dict | None:
    if item.get("status") == "cancelled":
        return None
    start = item.get("start") or {}
    if "date" in start:
        day, hhmm = date.fromisoformat(start["date"]), ""
    elif "dateTime" in start:
        dt = datetime.fromisoformat(start["dateTime"].replace("Z", "+00:00")).astimezone(JST)
        day, hhmm = dt.date(), dt.strftime("%H:%M")
    else:
        return None
    return {"uid": item.get("iCalUID") or item.get("id", ""), "day": day, "time": hhmm,
            "title": item.get("summary", ""), "description": item.get("description", "")}


def fetch(first: date, last: date) -> list[dict]:
    """first〜last（両方の日を含む）に始まる予定を、日本時間の日付で返す。1つでも読めなければ OAuthCalendarError。"""
    from googleapiclient.errors import HttpError

    service = _service()
    time_min = datetime.combine(first, time.min, JST).isoformat()
    time_max = (datetime.combine(last, time.min, JST) + timedelta(days=1)).isoformat()
    out = []
    for number, cal_id in enumerate(calendar_ids(), 1):
        token = None
        while True:
            try:
                resp = service.events().list(
                    calendarId=cal_id, timeMin=time_min, timeMax=time_max, singleEvents=True,
                    orderBy="startTime", maxResults=2500, pageToken=token, timeZone="Asia/Tokyo",
                ).execute()
            except HttpError as e:
                raise OAuthCalendarError(f"Googleカレンダー（{number}番目）を読めませんでした（エラー {e.resp.status}）。") from None
            except Exception as e:
                raise OAuthCalendarError(f"Googleカレンダー（{number}番目）に接続できませんでした（{type(e).__name__}）。") from None
            for item in resp.get("items", []):
                event = _to_event(item)
                if event and first <= event["day"] <= last:
                    out.append(event)
            token = resp.get("nextPageToken")
            if not token:
                break
    return out
