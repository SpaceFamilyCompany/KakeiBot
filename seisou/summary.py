"""期間の清掃の回数と売上の集計（Discord に依存しない部分）。"""

from __future__ import annotations

import calendar
import logging
from dataclasses import dataclass, field
from datetime import date, timedelta

from ical_source import is_configured as ical_configured

from . import config as cfgmod
from . import ledger
from .calendar_source import fetch_month

logger = logging.getLogger("kakeibo")


@dataclass
class Totals:
    """月別と物件別の (回数, 金額)。unchecked は物件名に一致せず数えなかった予定の件数。"""
    per_month: dict[int, tuple[int, int]] = field(default_factory=dict)
    per_prop: dict[str, tuple[int, int]] = field(default_factory=dict)
    month_props: dict[int, dict[str, tuple[int, int]]] = field(default_factory=dict)
    count: int = 0
    amount: int = 0
    unchecked: int = 0


def _add(table: dict, key, price: int) -> None:
    n, amount = table.get(key, (0, 0))
    table[key] = (n + 1, amount + price)


def aggregate(events: list[dict], cfg, year: int, m1: int, m2: int, wanted: list | None = None) -> Totals:
    wanted = cfg.properties if wanted is None else wanted
    totals = Totals()
    for month in range(m1, m2 + 1):
        jobs = ledger.build_jobs(events, year, month, cfg)
        totals.unchecked += sum(1 for s in jobs.skipped if s.reason != "除外キーワード")
        for job in jobs.jobs:
            if job.prop not in wanted:
                continue
            totals.count += 1
            totals.amount += job.price
            _add(totals.per_month, month, job.price)
            _add(totals.per_prop, job.prop.name, job.price)
            _add(totals.month_props.setdefault(month, {}), job.prop.name, job.price)
    return totals


def month_text(totals: Totals) -> str:
    return " / ".join(f"{m}月 {n}回 {ledger.yen(a)}" for m, (n, a) in totals.per_month.items())


def fetch_range(cfg, year: int, m1: int, m2: int) -> list[dict]:
    """期間の予定をまとめて取る（同期関数）。iCal なら1回、そうでなければ月ごと。"""
    if ical_configured():
        import ical_source

        last = calendar.monthrange(year, m2)[1]
        found = ical_source.fetch(date(year, m1, 1), date(year, m2, last))
        return [{k: e[k] for k in ("day", "title", "description")} for e in found]
    events = []
    for month in range(m1, m2 + 1):
        events += fetch_month(cfg.calendar_ids, year, month)
    return events


def document(cfg, today: date, year: int, m1: int, m2: int, label: str, totals: Totals,
             wanted: list, filename: str) -> ledger.Document:
    """集計を、明細書と同じ形の帳票にする。"""
    price_of = {p.name: p.price for p in wanted}
    rows = [[name, f"{n}", ledger.yen(price_of[name]) if price_of.get(name) else "－", ledger.yen(a)]
            for name, (n, a) in totals.per_prop.items()]
    summary, grand = ledger._tax_summary(cfg, totals.amount)
    period = (date(year, m1, 1), date(year, m2, calendar.monthrange(year, m2)[1]))
    client = cfg.client
    return ledger.Document(
        kind="statement", title="清掃の売上集計",
        recipient=str(client.get("name", "")), recipient_suffix=str(client.get("suffix", "御中")),
        issue_date=today, period=period, issuer=cfg.issuer,
        lead=f"対象：{label}　作業 {totals.count}件",
        total_label="合計金額" + ("（税込）" if cfg.tax_mode != "none" else ""), total=grand,
        columns=ledger.ITEM_COLUMNS, info=[("対象期間", ledger.period_text(period))],
        rows=rows, summary=summary,
        notes=["月別：" + month_text(totals), "ランドリー代・備品購入代は含みません。"],
        filename=filename)


def data_for_ai(today: date, past_days: int = 90, future_days: int = 31, max_events: int = 250) -> str:
    """経理AIに渡す、清掃の売上（今年・月別・物件別）と予定の一覧。同期関数なので to_thread で呼ぶこと。"""
    try:
        cfg = cfgmod.load()
        events = fetch_range(cfg, today.year, 1, 12)
    except Exception as e:  # 読めないことも、AIに正しく伝える
        logger.warning(f"経理AI用のカレンダー取得に失敗: {type(e).__name__}")
        return "カレンダー：読み取れませんでした。"
    totals = aggregate(events, cfg, today.year, 1, 12)
    lines = [f"清掃の売上（{today.year}年。予定表の予定×単価。ランドリー代・備品代は含まない）"]
    for month, (n, amount) in totals.per_month.items():
        state = "予定を含む" if month >= today.month else "実績"
        detail = "、".join(f"{k} {c}件 {ledger.yen(a)}" for k, (c, a) in totals.month_props[month].items())
        lines.append(f"{month}月（{state}）：{n}件 {ledger.yen(amount)}／{detail}")
    lines.append(f"合計：{totals.count}件 {ledger.yen(totals.amount)}（税の扱い：{cfg.tax_mode}）")
    zero = [p.name for p in cfg.properties if not p.price]
    if zero:
        lines.append("単価が未入力（金額は0円で計算）：" + "、".join(zero))
    first, last = today - timedelta(days=past_days), today + timedelta(days=future_days)
    near = sorted((e for e in events if first <= e["day"] <= last), key=lambda e: e["day"])
    lines.append(f"予定の一覧（{first}〜{last}。年をまたぐ分は含まない。{len(near)}件）")
    lines += [f"{e['day']} {str(e.get('title') or '')[:60]}" for e in near[-max_events:]]
    return "\n".join(lines)
