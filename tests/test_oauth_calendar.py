"""Googleのログインで読むカレンダーを、偽のサービスで確かめる（通信しない）。"""

import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ical_source
import oauth_calendar


class Req:
    def __init__(self, pages):
        self.pages = pages

    def execute(self):
        r = self.pages.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


class FakeService:
    def __init__(self, *pages):
        self.pages, self.calls = list(pages), []

    def events(self):
        return self

    def list(self, **kwargs):
        self.calls.append(kwargs)
        return Req(self.pages)


def item(summary, start, uid=None, status="confirmed"):
    return {"iCalUID": uid or summary, "summary": summary, "status": status, "start": start}


@pytest.fixture
def token(tmp_path, monkeypatch):
    monkeypatch.setattr(oauth_calendar, "TOKEN_PATH", tmp_path / "token.pickle")
    monkeypatch.delenv("CALENDAR_ICAL_URL", raising=False)
    monkeypatch.delenv("CALENDAR_OAUTH_IDS", raising=False)
    (tmp_path / "token.pickle").write_bytes(b"x")


def test_events_are_read_in_japan_time_with_pagination(token, monkeypatch):
    service = FakeService(
        {"items": [item("終日", {"date": "2026-11-20"}), item("中止", {"dateTime": "2026-11-21T10:00:00+09:00"}, status="cancelled"),
                   item("世界時", {"dateTime": "2026-10-31T16:00:00Z"})], "nextPageToken": "p2"},
        {"items": [item("朝", {"dateTime": "2026-11-30T23:30:00+09:00"}), item("範囲外", {"dateTime": "2026-12-01T00:00:00+09:00"})]})
    monkeypatch.setattr(oauth_calendar, "_service", lambda: service)
    events = oauth_calendar.fetch(date(2026, 11, 1), date(2026, 11, 30))
    assert [(e["day"].isoformat(), e["time"], e["title"]) for e in events] == [
        ("2026-11-20", "", "終日"), ("2026-11-01", "01:00", "世界時"), ("2026-11-30", "23:30", "朝")]
    assert len(service.calls) == 2 and service.calls[1]["pageToken"] == "p2" and service.calls[0]["calendarId"] == "primary"
    assert service.calls[0]["timeMin"].startswith("2026-11-01T00:00:00+09:00")
    assert service.calls[0]["timeMax"].startswith("2026-12-01T00:00:00+09:00")


def test_errors_never_contain_secrets(token, monkeypatch):
    from googleapiclient.errors import HttpError
    from types import SimpleNamespace as NS
    monkeypatch.setattr(oauth_calendar, "_service", lambda: FakeService(HttpError(NS(status=403, reason="SECRET"), b"SECRET-BODY")))
    with pytest.raises(oauth_calendar.OAuthCalendarError) as e:
        oauth_calendar.fetch(date(2026, 11, 1), date(2026, 11, 30))
    assert "403" in str(e.value) and "SECRET" not in str(e.value)
    monkeypatch.setattr(oauth_calendar, "_service", lambda: FakeService(ConnectionError("https://x/?token=SECRET")))
    with pytest.raises(oauth_calendar.OAuthCalendarError) as e:
        oauth_calendar.fetch(date(2026, 11, 1), date(2026, 11, 30))
    assert "SECRET" not in str(e.value) and "ConnectionError" in str(e.value)


def test_broken_token_file_is_reported_without_details(token):
    with pytest.raises(oauth_calendar.OAuthCalendarError) as e:
        oauth_calendar._service()
    assert "token.pickle" in str(e.value)


def test_ical_source_uses_login_and_counts_duplicates_once(token, monkeypatch):
    assert ical_source.is_configured()
    monkeypatch.setattr(oauth_calendar, "fetch", lambda a, b: [
        {"uid": "u1", "day": date(2026, 11, 3), "time": "", "title": "物件A", "description": ""}])
    assert [e["title"] for e in ical_source.fetch(date(2026, 11, 1), date(2026, 11, 30))] == ["物件A"]
    monkeypatch.setattr(oauth_calendar, "fetch", lambda a, b: (_ for _ in ()).throw(oauth_calendar.OAuthCalendarError("ログインが切れています。")))
    with pytest.raises(ical_source.IcalError, match="ログインが切れ"):
        ical_source.fetch(date(2026, 11, 1), date(2026, 11, 30))


def test_not_configured_without_token_and_url(tmp_path, monkeypatch):
    monkeypatch.setattr(oauth_calendar, "TOKEN_PATH", tmp_path / "none.pickle")
    monkeypatch.delenv("CALENDAR_ICAL_URL", raising=False)
    assert not ical_source.is_configured()
