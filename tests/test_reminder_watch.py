"""リマインダーの判定と、失敗の知らせ方を確かめる（通信はしない）。"""

import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import calendar_manager
from reminder_watch import ReminderWatcher

JST = timezone(timedelta(hours=9))
T0 = datetime(2027, 1, 5, 9, 0, tzinfo=JST)


def event(minutes, id="a", cal="c"):
    return {"id": id, "title": "打ち合わせ", "calendar_id": cal,
            "start": (T0 + timedelta(minutes=minutes)).isoformat()}


class Calendar:
    def __init__(self, *events):
        self.events, self.error, self.calls = list(events), None, 0

    def __call__(self, cal_id, time_min, time_max):
        self.calls += 1
        if self.error:
            raise self.error
        return [e for e in self.events if e["calendar_id"] == cal_id
                and ("T" not in e["start"] or time_min < datetime.fromisoformat(e["start"]) < time_max)]


def run(watcher, minutes, ids=("c",), deliver=True):
    """0分から1分ごとに動かし、(何分目か, 予定のID) と (何分目か, 例外) を返す。"""
    sent, notices = [], []
    for m in minutes:
        now = T0 + timedelta(minutes=m)
        due, changes = watcher.poll(list(ids), now)
        for e in due:
            sent.append((m, e["id"]))
            if deliver:
                watcher.mark_reminded(e)
        for cal_id, error in changes:
            notices.append((m, error))
            if deliver:
                watcher.mark_notified(cal_id, error, now)
    return sent, notices


def test_reminds_once_30_minutes_before():
    assert run(ReminderWatcher(Calendar(event(75))), range(120)) == ([(45, "a")], [])


def test_a_day_costs_far_fewer_calls():
    calendar = Calendar()
    run(ReminderWatcher(calendar), range(24 * 60), ids=("c", "d"))
    assert calendar.calls == 288          # 直す前は 1分ごと × 2つ = 2,880回


def test_event_added_late_is_still_reminded():
    calendar = Calendar()
    watcher = ReminderWatcher(calendar)
    run(watcher, range(0, 5))
    calendar.events.append(event(33))     # 控えを取ったあとに、28分後の予定が入った
    assert run(watcher, range(5, 40))[0] == [(10, "a")]


def test_moved_or_deleted_event_is_not_reminded_at_the_old_time():
    calendar = Calendar(event(35), event(36, id="b"))
    watcher = ReminderWatcher(calendar)
    run(watcher, range(0, 3))
    calendar.events = [event(95)]         # a は1時間後ろへ、b は削除
    assert run(watcher, range(3, 100))[0] == [(65, "a")]


def test_restart_does_not_repeat_and_all_day_is_ignored():
    all_day = {"id": "x", "title": "休み", "calendar_id": "c", "start": "2027-01-05"}
    assert run(ReminderWatcher(Calendar(event(20), all_day)), range(60)) == ([], [])


def test_undelivered_reminder_is_returned_again():
    sent, _ = run(ReminderWatcher(Calendar(event(35))), range(0, 8), deliver=False)
    assert sent == [(5, "a"), (6, "a"), (7, "a")]


def test_failure_is_reported_once_a_day_and_recovery_once():
    calendar = Calendar()
    calendar.error = error = RuntimeError("down")
    watcher = ReminderWatcher(calendar)
    day = 24 * 60
    assert run(watcher, range(0, day + 20))[1] == [(10, error), (day + 10, error)]
    calendar.error = None
    assert run(watcher, range(day + 20, day + 60))[1] == [(day + 20, None)]


def test_single_failure_is_silent_and_cached_event_still_fires():
    calendar = Calendar(event(45))
    watcher = ReminderWatcher(calendar)
    run(watcher, range(0, 10))
    calendar.error = RuntimeError("blip")
    sent, notices = run(watcher, range(10, 11))
    assert (sent, notices) == ([], [])
    assert run(watcher, range(11, 17))[0] == [(15, "a")]


def test_one_broken_calendar_does_not_stop_the_other():
    good = Calendar(event(75))

    def fetch(cal_id, time_min, time_max):
        if cal_id == "bad":
            raise RuntimeError("x")
        return good(cal_id, time_min, time_max)

    sent, notices = run(ReminderWatcher(fetch), range(60), ids=("bad", "c"))
    assert sent == [(45, "a")] and [m for m, _ in notices] == [10]


class RefreshError(Exception):
    pass


@pytest.mark.parametrize("error, word", [
    (RefreshError("invalid_grant secret"), "ログインが切れています"),
    (type("HttpError", (Exception,), {"resp": NS(status=403)})("secret"), "共有設定"),
    (TimeoutError("secret"), "通信できません"),
])
def test_explain_error_hides_details(error, word):
    text = calendar_manager.explain_error(error)
    assert word in text and "secret" not in text


# ── Botの返信（Discordの代わりに、送った文章をためる） ──

@pytest.fixture
def bot(monkeypatch, tmp_path):
    for key in ("DISCORD_BOT_TOKEN", "DISCORD_TOKEN", "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(key, "test")
    import bot as module

    async def save(user_id, func, *args):
        return {"title": "打ち合わせ", "google_event_id": "g", "google_calendar_id": "c"}

    monkeypatch.setattr(module, "save_schedule_change", save)
    monkeypatch.setattr(module, "calendar_ready", lambda cal_id: True)
    monkeypatch.setattr(module, "PERSONAL_CALENDAR_ID", "c")
    monkeypatch.setattr(module, "SHOP_CALENDAR_ID", "")
    return module


def channel():
    sent = []

    async def send(text, **kwargs):
        sent.append(text)

    return NS(send=send, sent=sent, id=1)


@pytest.mark.parametrize("error", [None, RefreshError("invalid_grant")])
def test_registration_reply_starts_with_the_result(bot, monkeypatch, error):
    def add_event(**kwargs):
        if error:
            raise error
        return {"id": "g"}

    monkeypatch.setattr(calendar_manager, "add_event", add_event)
    draft = {"title": "打ち合わせ", "date": "2027-01-05", "year": 2027, "month": 1, "start_time": "10:00"}
    ch = channel()
    message = NS(channel=ch, author=NS(id=7))
    asyncio.run(bot.handle_schedule_step(message, {"current_step": "confirm", "draft": draft}, "はい", datetime.now()))
    first = ch.sent[-1].splitlines()[0]
    assert ("追加できませんでした" in first) == bool(error)
    assert ("✅" in ch.sent[-1]) == (not error)
    assert "[schedule_id:" in ch.sent[-1]     # 返信で消せる目印は、失敗しても残す


def test_reminder_task_tells_the_user_when_the_calendar_is_unreadable(bot, monkeypatch):
    def fetch(cal_id, time_min, time_max):
        raise RefreshError("invalid_grant")

    watcher = ReminderWatcher(fetch)
    user = channel()

    async def fetch_user(user_id):
        return user

    monkeypatch.setattr(bot, "reminder_watcher", watcher)
    monkeypatch.setattr(bot, "REMINDER_USER_ID", "7")
    monkeypatch.setattr(bot, "bot", NS(fetch_user=fetch_user))

    async def scenario():
        await bot.reminder_task.coro()
        assert user.sent == []                # 1回の失敗では知らせない
        watcher._next_fetch = None
        await bot.reminder_task.coro()

    asyncio.run(scenario())
    assert len(user.sent) == 1 and "リマインダーが止まっています" in user.sent[0] and "ログイン" in user.sent[0]
