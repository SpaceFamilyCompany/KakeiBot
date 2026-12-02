"""seisou.yml の物件（追加・金額変更・削除）を書き換える。

書き換える前の内容は data/seisou_backups/ に残す（data/ は GitHub に上がらない）。
書き換えた内容は、読み込める形かを確かめてから保存する。
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

import yaml

from . import config as cfgmod
from .config import ConfigError, normalize

MAX_AMOUNT = 1_000_000
MAX_NAME = 40
BACKUP_DIR = Path("data") / "seisou_backups"


def config_path() -> Path:
    if os.getenv("SEISOU_CONFIG_YAML", "").strip():
        raise ConfigError("設定を環境変数 SEISOU_CONFIG_YAML で渡しているため、ここからは変えられません。")
    return Path(os.getenv("SEISOU_CONFIG", "seisou.yml"))


def parse_amount(text: str, label: str) -> int:
    t = normalize(str(text)).replace(",", "").replace("¥", "").replace("\\", "").replace("円", "").strip()
    if not t.isdigit() or int(t) > MAX_AMOUNT:
        raise ConfigError(f"{label}は 0〜{MAX_AMOUNT:,} の数字で入力してください（入力：「{text}」）")
    return int(t)


def split_aliases(text: str) -> list[str]:
    return [a.strip() for a in str(text).replace("、", ",").replace("，", ",").split(",") if a.strip()]


def _read() -> dict:
    path = config_path()
    if not path.exists():
        raise ConfigError(f"設定ファイル {path} がありません。")
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _write(raw: dict) -> None:
    path = config_path()
    text = yaml.safe_dump(raw, allow_unicode=True, sort_keys=False)
    cfgmod.parse(text)  # 読めない内容は保存しない
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    backup = BACKUP_DIR / f"seisou_{datetime.now():%Y%m%d_%H%M%S_%f}.yml"
    backup.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _find(raw: dict, name: str) -> dict:
    for p in raw.get("properties") or []:
        if str(p.get("name")) == name:
            return p
    raise ConfigError(f"物件「{name}」が見つかりません。")


def _check_names(raw: dict, names: list[str], own: str | None = None) -> None:
    used = set()
    for p in raw.get("properties") or []:
        if str(p.get("name")) == own:
            continue
        used |= {normalize(str(k)) for k in [p.get("name"), *(p.get("aliases") or [])]}
    for n in names:
        if not normalize(n) or len(n) > MAX_NAME:
            raise ConfigError(f"名前は1〜{MAX_NAME}文字で入力してください。")
        if normalize(n) in used:
            raise ConfigError(f"「{n}」は、ほかの物件で使われています。")


def add_property(name: str, price: str, wage: str, aliases: str = "") -> str:
    raw = _read()
    name, others = name.strip(), split_aliases(aliases)
    _check_names(raw, [name, *others])
    item = {"name": name, "aliases": others, "price": parse_amount(price, "単価"),
            "wage": parse_amount(wage or "0", "支払額"), "cleaner": ""}
    raw.setdefault("properties", []).append(item)
    _write(raw)
    return f"✅ 物件「{name}」を追加しました（単価 ¥{item['price']:,}・支払額 ¥{item['wage']:,}）。"


def update_property(name: str, price: str, wage: str, aliases: str) -> str:
    raw = _read()
    item = _find(raw, name)
    others = split_aliases(aliases)
    _check_names(raw, others, own=name)
    old = (item.get("price"), item.get("wage"))
    item["price"] = parse_amount(price, "単価")
    item["wage"] = parse_amount(wage or "0", "支払額")
    item["aliases"] = others
    _write(raw)
    return (f"✅ 物件「{name}」を変更しました。\n"
            f"単価 ¥{int(old[0] or 0):,} → ¥{item['price']:,}\n"
            f"支払額 ¥{int(old[1] or 0):,} → ¥{item['wage']:,}\n"
            f"別の書き方：{'、'.join(others) or 'なし'}")


def delete_property(name: str) -> str:
    raw = _read()
    item = _find(raw, name)
    if len(raw["properties"]) <= 1:
        raise ConfigError("最後の1件は削除できません。")
    raw["properties"].remove(item)
    groups = raw.get("groups") or {}
    for g in list(groups):
        groups[g] = [m for m in (groups[g] or []) if normalize(str(m)) != normalize(name)]
        if not groups[g]:
            del groups[g]
    _write(raw)
    return f"🗑️ 物件「{name}」を削除しました。"


# 帳票に載せる情報：(キー, 入力欄の名前)。Discord の入力欄は5つまで
INFO_FIELDS = {
    "issuer": [("name", "会社名・屋号"), ("address", "住所"), ("tel", "電話番号"),
               ("registration_number", "インボイス登録番号"), ("bank", "振込先（銀行・支店・口座・名義）")],
    "client": [("name", "請求先の名前"), ("suffix", "敬称（御中・様）"),
               ("payment_due", "支払期限"), ("invoice_prefix", "請求書番号の頭の文字")],
}
INFO_TITLES = {"issuer": "会社情報", "client": "請求先"}


def read_info(section: str) -> dict:
    current = _read().get(section) or {}
    return {key: str(current.get(key) or "") for key, _ in INFO_FIELDS[section]}


def update_info(section: str, values: dict) -> str:
    """返す文には、変えた項目の名前だけを入れる（口座番号などを、チャットとログに出さない）。"""
    raw = _read()
    current = dict(raw.get(section) or {})
    changed = []
    for key, label in INFO_FIELDS[section]:
        value = str(values.get(key, "")).strip()
        if value != str(current.get(key) or ""):
            current[key] = value
            changed.append(label)
    if not changed:
        return f"ℹ️ {INFO_TITLES[section]}は、変わっていません。"
    raw[section] = current
    _write(raw)
    return f"✅ {INFO_TITLES[section]}を変更しました：{'、'.join(changed)}"
