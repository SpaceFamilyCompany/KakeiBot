"""リマインダーの判定。

カレンダーは数分おきにまとめて読み、毎分の判定は手元の控えで行う（APIの呼び出しを減らすため）。
読めない状態が続いたら、黙って止まらずに、知らせる内容を返す。通信と送信はしない。
"""

from datetime import datetime, timedelta

FETCH_INTERVAL = timedelta(minutes=10)  # カレンダーを読み直す間隔
NOTIFY_AFTER   = 2                      # 続けて何回読めなかったら知らせるか（一時的な失敗では知らせない）
RENOTIFY_AFTER = timedelta(hours=24)    # 直らないとき、もう一度知らせるまでの時間


def start_of(event: dict) -> datetime | None:
    """開始時刻。終日の予定は None。"""
    if "T" not in event["start"]:
        return None
    return datetime.fromisoformat(event["start"].replace("Z", "+00:00"))


class ReminderWatcher:
    def __init__(self, fetch, minutes_ahead: int = 30):
        """fetch(calendar_id, time_min, time_max) は予定の一覧を返し、読めなければ例外を出す。"""
        self._fetch = fetch
        self._ahead = timedelta(minutes=minutes_ahead)
        self._next_fetch: datetime | None = None
        self._events: dict[str, list] = {}         # カレンダーごとの控え
        self._done: dict[tuple, datetime] = {}     # 通知済みの予定と、その開始時刻
        self._failures: dict[str, int] = {}        # 続けて読めなかった回数
        self._notified: dict[str, datetime] = {}   # 読めないことを知らせた時刻

    def poll(self, calendar_ids: list, now: datetime) -> tuple[list, list]:
        """(知らせる予定, カレンダーの状態の変化) を返す。

        状態の変化は (calendar_id, 例外)。読めるようになったときは (calendar_id, None)。
        送れたら mark_reminded / mark_notified を呼ぶ。呼ばなければ、予定は次の回に、状態は次に読んだときに、もう一度返す。
        """
        self._done = {k: t for k, t in self._done.items() if t > now - timedelta(hours=1)}
        changes = []
        if self._next_fetch is None or now >= self._next_fetch:
            changes = self._refresh(calendar_ids, now)
        elif self._due(now):
            # 控えを取ったあとに、時刻の変更や削除があったかもしれないので、送る前に読み直す
            changes = self._refresh(calendar_ids, now)
        return self._due(now), changes

    def mark_reminded(self, event: dict):
        self._done[self._key(event)] = start_of(event)

    def mark_notified(self, calendar_id: str, error: Exception | None, now: datetime):
        if error is None:
            self._notified.pop(calendar_id, None)
        else:
            self._notified[calendar_id] = now

    @staticmethod
    def _key(event: dict) -> tuple:
        return event["calendar_id"], event["id"], event["start"]

    def _due(self, now: datetime) -> list:
        due = []
        for events in self._events.values():
            for event in events:
                start = start_of(event)
                if start and now < start <= now + self._ahead and self._key(event) not in self._done:
                    due.append(event)
        return due

    def _refresh(self, calendar_ids: list, now: datetime) -> list:
        self._next_fetch = now + FETCH_INTERVAL
        # 2回分先まで控える。次の1回を読めなくても、通知が遅れない
        until = now + self._ahead + 2 * FETCH_INTERVAL + timedelta(minutes=1)
        changes = []
        for cal_id in calendar_ids:
            try:
                events = self._fetch(cal_id, now, until)
            except Exception as error:
                # 前の控えは残す。読めなくなる直前の予定は、控えから知らせられる
                self._failures[cal_id] = self._failures.get(cal_id, 0) + 1
                last = self._notified.get(cal_id)
                if self._failures[cal_id] >= NOTIFY_AFTER and (last is None or now - last >= RENOTIFY_AFTER):
                    changes.append((cal_id, error))
                continue
            self._failures[cal_id] = 0
            if cal_id in self._notified:
                changes.append((cal_id, None))
            elif cal_id not in self._events:
                # 起動した直後。再起動のたびに同じ予定を知らせないよう、通知の時刻を過ぎた予定は送らない
                for event in events:
                    start = start_of(event)
                    if start and start <= now + self._ahead - timedelta(minutes=1):
                        self.mark_reminded(event)
            self._events[cal_id] = events
        return changes
