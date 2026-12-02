"""旧本番にあった家計簿の機能（読み取り結果の確認・重複の整理・年間の収支・二重起動の防止）。"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

AMOUNT_MIN, AMOUNT_MAX = 1, 10_000_000


def check_receipt_items(items: list, categories: list, fallback: str = "その他経費") -> tuple[list | None, list[str]]:
    """レシートの読み取り結果を確かめる。金額が使えなければ (None, 理由)。"""
    warnings, checked = [], []
    for item in items or []:
        raw = item.get("amount")
        if isinstance(raw, str):
            raw = re.sub(r"[¥￥,円\s]", "", raw)
        try:
            amount = int(raw)
        except (TypeError, ValueError):
            return None, ["金額を数字として読み取れませんでした"]
        if not AMOUNT_MIN <= amount <= AMOUNT_MAX:  # 電話番号やレジ番号を金額にしない
            return None, [f"金額がおかしいです（{amount}）"]
        category = item.get("category")
        if category not in categories:
            warnings.append(f"カテゴリ「{category}」は一覧にないため「{fallback}」にしました")
            category = fallback
        checked.append({**item, "amount": amount, "category": category})
    if not checked:
        return None, ["金額を読み取れませんでした"]
    return checked, warnings


def find_duplicate_groups(records: list) -> tuple[list[list[dict]], list[list[dict]]]:
    """同じ画像ファイル名の記録を (消してよい組, 利用者が確かめる組) に分ける。
    消してよいのは、日付・金額・個人か仕事かが同じで、約1分以内に記録されたもの。"""
    groups = defaultdict(list)
    for record in records:
        parts = str(record.get("id", "")).split("_", 2)  # [日付, 時刻, 元ファイル名]
        if len(parts) == 3 and not parts[2].startswith("manual") and parts[2] != "income":
            groups[parts[2]].append(record)
    auto, manual = [], []
    for found in groups.values():
        if len(found) < 2:
            continue
        found.sort(key=lambda r: r["id"])
        same = len({(r.get("date"), r.get("amount"), r.get("purpose")) for r in found}) == 1
        try:
            first, last = (_seconds(r["id"].split("_")[1]) for r in (found[0], found[-1]))
            close = abs(last - first) <= 60
        except (ValueError, IndexError):
            close = False
        (auto if same and close else manual).append(found)
    return auto, manual


def _seconds(stamp: str) -> int:
    return int(stamp[:2]) * 3600 + int(stamp[2:4]) * 60 + int(stamp[4:6])


def year_summary(year: int, months: dict[int, list]) -> str:
    lines, income, spend = [], 0, 0
    for month, records in sorted(months.items()):
        if not records:
            continue
        i = sum(r["amount"] for r in records if r.get("type") == "収入")
        s = sum(r["amount"] for r in records if r.get("type") == "支出")
        income, spend = income + i, spend + s
        lines.append(f"  {month}月　収入 ¥{i:,} / 支出 ¥{s:,} / 差額 ¥{i - s:,}")
    if not lines:
        return f"📭 {year}年の記録はまだありません。"
    return "\n".join([f"📊 **{year}年の年間収支**", f"収入合計：¥{income:,}", f"支出合計：¥{spend:,}",
                      f"差額：¥{income - spend:,}", "", *lines, "",
                      "確定申告の書類は「確定申告用ファイル作って」で作れます。"])


_lock_handle = None


def acquire_single_instance_lock(path: Path) -> bool:
    """同じフォルダの Bot が二重に動かないようにする。ロックは終了時に OS が外す。"""
    global _lock_handle
    try:
        import msvcrt
    except ImportError:  # Windows 以外（Railway など）では何もしない
        return True
    handle = open(path, "a+")
    try:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        handle.close()
        return False
    _lock_handle = handle
    return True
