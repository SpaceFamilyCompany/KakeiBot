"""
ical_source.py
カレンダーの非公開URL（iCal形式）から予定を読む。読み取り専用。

URLを知っている人は予定を見られるので、URLをエラーやログに出さない。
"""

import os
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone

import requests

JST       = timezone(timedelta(hours=9))
MAX_BYTES = 20 * 1024 * 1024  # 20MB
WEEKDAYS  = "月火水木金土日"


class IcalError(Exception):
    """利用者にそのまま見せるエラー（URLは入れない）"""


def urls() -> list[str]:
    """環境変数 CALENDAR_ICAL_URL のURL。複数あるときは、空白かカンマで区切る。"""
    return os.getenv("CALENDAR_ICAL_URL", "").replace(",", " ").split()


def is_configured() -> bool:
    return bool(urls())


def _download(url: str, number: int) -> bytes:
    if url.startswith("webcal://"):
        url = "https://" + url[len("webcal://"):]
    if not url.startswith("https://"):
        raise IcalError(f"{number}番目のカレンダーURLが https:// で始まっていません。")
    # requests のエラーにはURLが入るので、from None で元のエラーを切り離す
    try:
        with requests.get(url, timeout=20, stream=True) as r:
            status = r.status_code
            body = b""
            if status == 200:
                for chunk in r.iter_content(64 * 1024):
                    body += chunk
                    if len(body) > MAX_BYTES:
                        break
    except requests.RequestException as e:
        raise IcalError(f"{number}番目のカレンダーに接続できませんでした（{type(e).__name__}）。") from None
    if status != 200:
        raise IcalError(f"{number}番目のカレンダーを読めませんでした（エラー {status}）。"
                        "非公開URL（iCal形式）が正しいか確認してください。")
    if len(body) > MAX_BYTES:
        raise IcalError(f"{number}番目のカレンダーのデータが大きすぎます。")
    if not body.lstrip(b"\xef\xbb\xbf \r\n").startswith(b"BEGIN:VCALENDAR"):
        raise IcalError(f"{number}番目のURLは、iCal形式ではありません。"
                        "「iCal形式の非公開URL」を設定してください。")
    return body


def _to_event(item) -> dict | None:
    if str(item.get("STATUS", "")).upper() == "CANCELLED" or "DTSTART" not in item:
        return None
    start = item["DTSTART"].dt
    all_day = not isinstance(start, datetime)
    if not all_day:
        start = start.replace(tzinfo=JST) if start.tzinfo is None else start.astimezone(JST)
    return {
        "uid": str(item.get("UID", "")),
        "day": start if all_day else start.date(),
        "time": "" if all_day else start.strftime("%H:%M"),
        "title": str(item.get("SUMMARY", "")),
        "description": str(item.get("DESCRIPTION", "")),
    }


def parse(body: bytes, first: date, last: date) -> list[dict]:
    """first〜last（両方の日を含む）に始まる予定を、日本時間の日付で返す。"""
    import icalendar
    import recurring_ical_events

    # 月の境目の予定が抜けないよう、前後の日も読んでから日本時間の日付で絞る
    begin = datetime.combine(first, datetime.min.time(), JST) - timedelta(days=1)
    end   = datetime.combine(last, datetime.min.time(), JST) + timedelta(days=2)
    found = recurring_ical_events.of(icalendar.Calendar.from_ical(body)).between(begin, end)
    events = [e for e in map(_to_event, found) if e]
    return [e for e in events if first <= e["day"] <= last]


def fetch(first: date, last: date) -> list[dict]:
    """全部のカレンダーの予定を返す。1つでも読めなければ IcalError を出す。
    （一部だけで帳票を作ると、清掃の回数が足りなくなるため）"""
    out, seen = [], set()
    for number, url in enumerate(urls(), 1):
        body = _download(url, number)
        try:
            events = parse(body, first, last)
        except Exception as e:
            raise IcalError(f"{number}番目のカレンダーの内容を読み取れませんでした"
                            f"（{type(e).__name__}）。") from None
        for e in events:
            # 同じ予定が複数のカレンダーに入っていても1回だけ数える
            key = (e["uid"] or id(e), e["day"])
            if key not in seen:
                seen.add(key)
                out.append(e)
    return sorted(out, key=lambda e: (e["day"], e["time"]))


def title_matches(keyword: str, title: str) -> bool:
    """予定名に言葉が入っているか。全角半角・大文字小文字は区別しない。
    数字だけの言葉（「01」）は、別の数字の一部（「2001」）には一致させない。"""
    k = unicodedata.normalize("NFKC", keyword or "").lower().strip()
    t = unicodedata.normalize("NFKC", title or "").lower()
    if not k:
        return False
    if k.isdigit():
        return re.search(rf"(?<!\d){re.escape(k)}(?!\d)", t) is not None
    return k in t


def count_by_keywords(events: list[dict], keywords: list[str]) -> dict:
    """言葉を含む予定を数える。合算では、複数の言葉に当たる予定も1件と数える。"""
    keywords = list(dict.fromkeys(k.strip() for k in keywords if k and k.strip()))
    per_keyword = {k: 0 for k in keywords}
    per_month: dict[tuple[int, int], int] = {}
    total = 0
    for e in events:
        hit = [k for k in keywords if title_matches(k, e["title"])]
        for k in hit:
            per_keyword[k] += 1
        if hit:
            total += 1
            key = (e["day"].year, e["day"].month)
            per_month[key] = per_month.get(key, 0) + 1
    return {"total": total, "per_keyword": per_keyword, "per_month": dict(sorted(per_month.items()))}


def format_line(e: dict) -> str:
    d = e["day"]
    return f"🗓️ {d.month}/{d.day}（{WEEKDAYS[d.weekday()]}）{e['time'] or '終日'}　{e['title'] or '（無題）'}"
