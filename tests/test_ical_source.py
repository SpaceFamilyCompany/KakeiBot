"""iCalの予定の読み取りを、架空の予定で確かめる（通信はしない）。"""

import logging
import sys
import traceback
from datetime import date
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ical_source
from seisou import calendar_source, config

SECRET = "https://example.invalid/private-SECRET/basic.ics"
ICS = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//test//JA
X-WR-TIMEZONE:Asia/Tokyo
BEGIN:VTIMEZONE
TZID:Asia/Tokyo
BEGIN:STANDARD
TZOFFSETFROM:+0900
TZOFFSETTO:+0900
TZNAME:JST
DTSTART:19700101T000000
END:STANDARD
END:VTIMEZONE
BEGIN:VEVENT
UID:weekly@test
DTSTAMP:20261001T000000Z
DTSTART;TZID=Asia/Tokyo:20261005T100000
DTEND;TZID=Asia/Tokyo:20261005T110000
RRULE:FREQ=WEEKLY;BYDAY=MO
EXDATE;TZID=Asia/Tokyo:20261109T100000
SUMMARY:WEEKLY
END:VEVENT
BEGIN:VEVENT
UID:weekly@test
DTSTAMP:20261001T000000Z
RECURRENCE-ID;TZID=Asia/Tokyo:20261116T100000
DTSTART;TZID=Asia/Tokyo:20261118T150000
DTEND;TZID=Asia/Tokyo:20261118T160000
SUMMARY:WEEKLY MOVED
END:VEVENT
BEGIN:VEVENT
UID:allday@test
DTSTAMP:20261001T000000Z
DTSTART;VALUE=DATE:20261120
DTEND;VALUE=DATE:20261121
SUMMARY:ALLDAY
END:VEVENT
BEGIN:VEVENT
UID:utc@test
DTSTAMP:20261001T000000Z
DTSTART:20261031T160000Z
DTEND:20261031T170000Z
SUMMARY:UTC NOV1 JST
END:VEVENT
BEGIN:VEVENT
UID:cancel@test
DTSTAMP:20261001T000000Z
DTSTART;TZID=Asia/Tokyo:20261125T100000
DTEND;TZID=Asia/Tokyo:20261125T110000
STATUS:CANCELLED
SUMMARY:CANCELLED
END:VEVENT
BEGIN:VEVENT
UID:dec@test
DTSTAMP:20261001T000000Z
DTSTART;TZID=Asia/Tokyo:20261201T000000
DTEND;TZID=Asia/Tokyo:20261201T010000
SUMMARY:DEC1
END:VEVENT
END:VCALENDAR
""".replace("\n", "\r\n").encode()


class Response:
    def __init__(self, body=ICS, status=200):
        self.body, self.status_code = body, status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def iter_content(self, size):
        yield self.body


@pytest.fixture
def serve(monkeypatch):
    def set_up(*responses, url=SECRET):
        it = iter(responses)
        monkeypatch.setenv("CALENDAR_ICAL_URL", url)

        def get(*args, **kwargs):
            r = next(it)
            if isinstance(r, Exception):
                raise r
            return r

        monkeypatch.setattr(ical_source.requests, "get", get)
    return set_up


def test_november_events(serve):
    serve(Response())
    events = calendar_source.fetch_month([], 2026, 11)
    assert [(e["day"].isoformat(), e["title"]) for e in events] == [
        ("2026-11-01", "UTC NOV1 JST"),   # 世界時では10月31日
        ("2026-11-02", "WEEKLY"),         # 11月9日は1回だけ削除した
        ("2026-11-18", "WEEKLY MOVED"),   # 11月16日から移動した
        ("2026-11-20", "ALLDAY"),
        ("2026-11-23", "WEEKLY"),
        ("2026-11-30", "WEEKLY"),
    ]                                     # 中止の予定と12月1日の予定は入らない


def test_months_do_not_overlap(serve):
    serve(Response(), Response(), Response())
    oct_, nov, dec = (calendar_source.fetch_month([], 2026, m) for m in (10, 11, 12))
    days = [e["day"] for e in oct_ + nov + dec]
    assert {d.month for d in (e["day"] for e in oct_)} == {10}
    assert {d.month for d in (e["day"] for e in dec)} == {12}
    assert date(2026, 12, 1) in days


def test_same_event_in_two_calendars_counts_once(serve):
    serve(Response(), Response(), url=f"{SECRET}, {SECRET}2")
    assert len(calendar_source.fetch_month([], 2026, 11)) == 6


@pytest.mark.parametrize("bad", [
    Response(status=404),
    Response(b"<html>login</html>"),
    Response(b"BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nDTSTART:broken\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"),
    requests.ConnectionError(f"failed: {SECRET}"),
])
def test_one_failure_stops_everything_and_hides_url(serve, bad, caplog):
    serve(Response(), bad, url=f"{SECRET} {SECRET}2")
    with caplog.at_level(logging.DEBUG), pytest.raises(ical_source.IcalError) as e:
        calendar_source.fetch_month([], 2026, 11)
    text = str(e.value) + "".join(traceback.format_exception(e.value)) + caplog.text
    assert "2番目" in str(e.value)
    assert "SECRET" not in text


def test_http_url_is_rejected(serve):
    serve(url="http://example.invalid/SECRET")
    with pytest.raises(ical_source.IcalError, match="https"):
        ical_source.fetch(date(2026, 11, 1), date(2026, 11, 30))


def test_calendar_id_is_optional_only_with_ical(monkeypatch):
    text = "properties:\n  - {name: 物件A, price: 8000, wage: 5000}\n"
    monkeypatch.delenv("CALENDAR_ICAL_URL", raising=False)
    with pytest.raises(config.ConfigError, match="calendar.ids"):
        config.parse(text)
    monkeypatch.setenv("CALENDAR_ICAL_URL", SECRET)
    assert config.parse(text).calendar_ids == []


def test_keyword_count_is_union_and_ignores_width_and_digits_inside_numbers():
    from datetime import date as d
    ev = lambda day, title: {"day": day, "title": title, "time": "", "description": "", "uid": title}
    events = [ev(d(2026, 8, 1), "CASA01"), ev(d(2026, 8, 2), "０１"), ev(d(2026, 9, 3), "casa02"), ev(d(2026, 9, 4), "01 02"),
              ev(d(2026, 9, 5), "2001"), ev(d(2026, 9, 6), "ﾒﾛｳin13:30"), ev(d(2026, 10, 7), "休み")]
    r = ical_source.count_by_keywords(events, ["01", "02"])
    assert r["total"] == 4 and r["per_keyword"] == {"01": 3, "02": 2}
    assert r["per_month"] == {(2026, 8): 2, (2026, 9): 2}
    assert ical_source.count_by_keywords(events, ["メロウ"])["total"] == 1       # 半角カナも一致する
    assert ical_source.count_by_keywords(events, ["", " "])["total"] == 0


def test_repeated_keywords_are_counted_once():
    from datetime import date as d
    events = [{"day": d(2026, 8, 1), "title": "CASA01", "time": "", "description": "", "uid": "1"},
              {"day": d(2026, 8, 2), "title": "02", "time": "", "description": "", "uid": "2"}]
    r = ical_source.count_by_keywords(events, ["01", "02", "01", " 01 "])
    assert r["per_keyword"] == {"01": 1, "02": 1} and r["total"] == 2


def _explain(monkeypatch, events=None, error=None, url=True):
    import oauth_calendar
    monkeypatch.setattr(oauth_calendar, "is_available", lambda: False)  # このPCのtoken.pickleに左右されないようにする
    from datetime import date as d
    if url:
        monkeypatch.setenv("CALENDAR_ICAL_URL", SECRET)
    else:
        monkeypatch.delenv("CALENDAR_ICAL_URL", raising=False)

    def fetch(a, b):
        if error:
            raise error
        return events or []
    monkeypatch.setattr(ical_source, "fetch", fetch)
    return ical_source.explain_empty(2026, 11, d(2026, 12, 2))


def test_explain_empty_unconfigured_error_and_empty_calendar(monkeypatch):
    assert "未設定" in "".join(_explain(monkeypatch, url=False))
    text = "".join(_explain(monkeypatch, error=ical_source.IcalError("1番目のカレンダーを読めませんでした（エラー 404）。")))
    assert "404" in text and "SECRET" not in text
    assert "1件もありません" in "".join(_explain(monkeypatch, events=[]))


def test_explain_empty_names_the_last_event_and_next_step(monkeypatch):
    from datetime import date as d
    ev = lambda day: {"day": day, "title": "山田さん宅", "time": "", "description": "", "uid": str(day)}
    before = "".join(_explain(monkeypatch, events=[ev(d(2026, 10, 29)), ev(d(2026, 5, 1))]))
    assert "2026年10月29日" in before and "2026年11月の予定は、このカレンダーにまだありません" in before and "カンマで区切って" in before
    assert "反映には、時間がかかる" in before and "山田" not in before
    other = "".join(_explain(monkeypatch, events=[ev(d(2026, 10, 29)), ev(d(2026, 12, 20))]))
    assert "ほかの月にはありますが" in other
