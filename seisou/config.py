"""清掃帳票の設定（seisou.yml）を読み込む。"""

from __future__ import annotations

import os
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import yaml


class ConfigError(Exception):
    """設定ファイルが無い・書き方が間違っているとき。メッセージはそのまま利用者に見せる。"""


def normalize(text: str) -> str:
    """全角半角・大文字小文字・空白の違いを無視して比べるための正規化。"""
    text = unicodedata.normalize("NFKC", text or "").lower()
    return "".join(text.split())


@dataclass
class Property:
    name: str
    price: int
    wage: int
    cleaner: str = ""
    aliases: list[str] = field(default_factory=list)

    @property
    def keys(self) -> list[str]:
        """タイトル照合に使う文字列（正規化済み・長い順）。"""
        keys = {normalize(k) for k in [self.name, *self.aliases] if normalize(k)}
        return sorted(keys, key=len, reverse=True)


@dataclass
class Cleaner:
    name: str
    full_name: str = ""
    withholding: bool = False

    @property
    def display_name(self) -> str:
        return self.full_name or self.name


@dataclass
class Config:
    issuer: dict
    client: dict
    tax_mode: str
    tax_rate: int
    calendar_ids: list[str]
    skip_keywords: list[str]
    properties: list[Property]
    groups: dict[str, list[str]]
    cleaners: dict[str, Cleaner]
    payslip: dict

    def property_by_name(self, name: str) -> Property | None:
        key = normalize(name)
        for p in self.properties:
            if key in {normalize(p.name), *(normalize(a) for a in p.aliases)}:
                return p
        return None

    def cleaner(self, name: str) -> Cleaner:
        return self.cleaners.get(name) or Cleaner(name=name)


def _int(value, where: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ConfigError(f"{where} は数字で書いてください（今は「{value}」）")


def load_text() -> str:
    env = os.getenv("SEISOU_CONFIG_YAML", "").strip()
    if env:
        return env
    path = Path(os.getenv("SEISOU_CONFIG", "seisou.yml"))
    if not path.exists():
        raise ConfigError(
            f"設定ファイル {path} がありません。seisou.example.yml をコピーして作ってください。"
        )
    return path.read_text(encoding="utf-8")


def parse(text: str) -> Config:
    try:
        raw = yaml.safe_load(text) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"設定ファイルの書き方に誤りがあります: {e}")

    props = []
    for i, p in enumerate(raw.get("properties") or [], 1):
        if not p or not p.get("name"):
            raise ConfigError(f"properties の {i} 件目に name がありません")
        name = str(p["name"])
        props.append(Property(
            name=name,
            price=_int(p.get("price"), f"物件「{name}」の price"),
            wage=_int(p.get("wage"), f"物件「{name}」の wage"),
            cleaner=str(p.get("cleaner") or ""),
            aliases=[str(a) for a in (p.get("aliases") or [])],
        ))
    if not props:
        raise ConfigError("properties に物件が1件も登録されていません")

    names = [normalize(p.name) for p in props]
    if len(names) != len(set(names)):
        raise ConfigError("properties に同じ名前の物件が2回登録されています")

    groups = {}
    for gname, members in (raw.get("groups") or {}).items():
        members = [str(m) for m in (members or [])]
        for m in members:
            if not any(normalize(m) == n for n in names):
                raise ConfigError(f"グループ「{gname}」の「{m}」が properties にありません")
        groups[str(gname)] = members

    cleaners = {}
    for cname, c in (raw.get("cleaners") or {}).items():
        c = c or {}
        cleaners[str(cname)] = Cleaner(
            name=str(cname),
            full_name=str(c.get("full_name") or ""),
            withholding=bool(c.get("withholding", False)),
        )

    tax = raw.get("tax") or {}
    mode = str(tax.get("mode", "exclusive"))
    if mode not in ("exclusive", "inclusive", "none"):
        raise ConfigError("tax.mode は exclusive / inclusive / none のどれかにしてください")

    cal = raw.get("calendar") or {}
    ids = [str(i) for i in (cal.get("ids") or [])]
    # iCal の非公開URLで読むときは、カレンダーIDは要らない
    if not ids and not os.getenv("CALENDAR_ICAL_URL", "").strip():
        raise ConfigError("calendar.ids にカレンダーIDを1つ以上書いてください")

    return Config(
        issuer=raw.get("issuer") or {},
        client=raw.get("client") or {},
        tax_mode=mode,
        tax_rate=_int(tax.get("rate", 10), "tax.rate"),
        calendar_ids=ids,
        skip_keywords=[str(k) for k in (cal.get("skip_keywords") or [])],
        properties=props,
        groups=groups,
        cleaners=cleaners,
        payslip=raw.get("payslip") or {},
    )


def load() -> Config:
    return parse(load_text())
