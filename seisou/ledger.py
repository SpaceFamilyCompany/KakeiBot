"""カレンダーの予定を清掃実績に変え、明細書・請求書・賃金明細書の中身を組み立てる。

ここは Discord にも Google にも依存しない。テストしやすいように純粋な計算だけを置く。
"""

from __future__ import annotations

import calendar
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, timedelta

from .config import Config, Property, normalize


# ────────────────────────────────────────────
# 清掃実績
# ────────────────────────────────────────────

DEFAULT_WORK = "清掃"


@dataclass
class Job:
    day: date
    prop: Property
    cleaners: list[str]
    title: str
    work: str = DEFAULT_WORK     # 品目に出す作業名（ルームクリーニングなど）
    price: int = 0               # 請求単価
    wage: int = 0                # 清掃者への支払額
    wage_given: bool = True      # 特殊作業で賃金が書かれていなければ False（要確認に出す）

    @property
    def item(self) -> str:
        return f"{self.prop.name} {self.work}"


@dataclass
class Skipped:
    day: date
    title: str
    reason: str


@dataclass
class MonthJobs:
    year: int
    month: int
    jobs: list[Job]
    skipped: list[Skipped]

    @property
    def start(self) -> date:
        return date(self.year, self.month, 1)

    @property
    def end(self) -> date:
        return date(self.year, self.month, calendar.monthrange(self.year, self.month)[1])


_TAG = re.compile(r"<[^>]+>")


def _cleaners_from_description(desc: str, label: str) -> list[str]:
    """説明欄の「担当: 田中、佐藤」から担当者を取り出す。"""
    text = _TAG.sub("\n", desc or "").replace("&nbsp;", " ")
    m = re.search(rf"{re.escape(label)}\s*[:：]\s*(.+)", text)
    if not m:
        return []
    names = re.split(r"[、,，/／・\s]+", m.group(1).strip())
    return [n for n in names if n]


_AMOUNT = re.compile(
    r"[¥￥]?\s*(?:(\d+(?:\.\d+)?)\s*万|(\d{1,3}(?:,\d{3})+|\d{3,}))\s*円?")


def _amount(m: re.Match) -> int:
    if m.group(1):
        return round(float(m.group(1)) * 10000)
    return int(m.group(2).replace(",", ""))


def _wage_from_description(desc: str) -> int | None:
    """説明欄の「賃金: 8000」を読む。"""
    text = unicodedata.normalize("NFKC", _TAG.sub("\n", desc or ""))
    m = re.search(r"(?:賃金|給料|支払)\s*[:：]\s*(.+)", text)
    if not m:
        return None
    a = _AMOUNT.search(m.group(1))
    return _amount(a) if a else None


def split_work(title: str, prop: Property) -> tuple[str, int | None]:
    """タイトルから作業名と金額を取り出す。

    「物件A ルームクリーニング 15000」→ ("ルームクリーニング", 15000)
    「物件A」「物件A 清掃」          → ("清掃", None)
    金額が書いていなければ、通常の清掃として扱う。
    """
    t = unicodedata.normalize("NFKC", title)
    # 物件名を先に取り除く（物件名に含まれる数字を金額と取り違えないため）
    for key in sorted([prop.name, *prop.aliases], key=len, reverse=True):
        k = unicodedata.normalize("NFKC", key)
        if k and k.lower() in t.lower():
            i = t.lower().index(k.lower())
            t = t[:i] + " " + t[i + len(k):]
            break
    found = list(_AMOUNT.finditer(t))
    if not found:
        return DEFAULT_WORK, None
    last = found[-1]
    price = _amount(last)
    work = (t[:last.start()] + " " + t[last.end():])
    work = " ".join(work.replace("　", " ").split()).strip(" ・-/：:")
    return work or DEFAULT_WORK, price


def match_property(title: str, cfg: Config) -> tuple[Property | None, str]:
    """タイトルに含まれる物件を探す。(物件, 見つからない理由)。"""
    t = normalize(title)
    best_len, found = 0, []
    for p in cfg.properties:
        hit = next((k for k in p.keys if k in t), None)
        if not hit:
            continue
        if len(hit) > best_len:
            best_len, found = len(hit), [p]
        elif len(hit) == best_len:
            found.append(p)
    if not found:
        return None, "物件名が見つからない"
    if len(found) > 1:
        return None, "複数の物件に当てはまる（" + "・".join(p.name for p in found) + "）"
    return found[0], ""


def build_jobs(events: list[dict], year: int, month: int, cfg: Config) -> MonthJobs:
    """events は {"day": date, "title": str, "description": str} のリスト。"""
    result = MonthJobs(year, month, [], [])
    skip = [normalize(k) for k in cfg.skip_keywords if normalize(k)]
    for ev in sorted(events, key=lambda e: (e["day"], e["title"])):
        day, title = ev["day"], ev.get("title") or ""
        if (day.year, day.month) != (year, month):
            continue
        if any(k in normalize(title) for k in skip):
            result.skipped.append(Skipped(day, title, "除外キーワード"))
            continue
        prop, reason = match_property(title, cfg)
        if not prop:
            result.skipped.append(Skipped(day, title, reason))
            continue
        cleaners = _cleaners_from_description(ev.get("description", ""), cfg.cleaner_label)
        if not cleaners and prop.cleaner:
            cleaners = [prop.cleaner]
        work, price = split_work(title, prop)
        if price is None:                       # 通常の清掃：物件の単価
            job = Job(day, prop, cleaners, title, DEFAULT_WORK, prop.price, prop.wage)
        else:                                   # 特殊作業：タイトルの金額、賃金は説明欄
            wage = _wage_from_description(ev.get("description", ""))
            job = Job(day, prop, cleaners, title, work, price,
                      prop.wage if wage is None else wage, wage is not None)
        result.jobs.append(job)
    return result


# ────────────────────────────────────────────
# 帳票の中身（PDF・Excel・画像の共通モデル）
# ────────────────────────────────────────────

@dataclass
class Column:
    name: str
    width: float          # 全体を 1.0 とした比率
    align: str = "left"   # left / right / center


@dataclass
class Document:
    kind: str                     # statement / invoice / payslip
    title: str
    recipient: str
    recipient_suffix: str
    issue_date: date
    period: tuple[date, date]
    issuer: dict
    lead: str
    total_label: str
    total: int
    columns: list[Column]
    rows: list[list[str]]
    summary: list[tuple[str, str]]
    number: str = ""
    info: list[tuple[str, str]] = field(default_factory=list)   # 請求書番号・支払期限など
    notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)            # 画面確認用。帳票には載せない
    filename: str = ""


def yen(n: int) -> str:
    return f"¥{n:,}"


def md(d: date) -> str:
    return f"{d.month}/{d.day}"


_WEEK = "月火水木金土日"


def md_w(d: date) -> str:
    return f"{d.month}/{d.day}({_WEEK[d.weekday()]})"


def jdate(d: date) -> str:
    return f"{d.year}年{d.month}月{d.day}日"


def period_text(p: tuple[date, date]) -> str:
    return f"{jdate(p[0])} 〜 {jdate(p[1])}"


def calc_tax(amount: int, mode: str, rate: int) -> tuple[int, int, int]:
    """(税抜, 消費税, 税込)。端数は請求書1枚につき1回だけ切り捨てる。"""
    if mode == "exclusive":
        tax = amount * rate // 100
        return amount, tax, amount + tax
    if mode == "inclusive":
        tax = amount * rate // (100 + rate)
        return amount - tax, tax, amount
    return amount, 0, amount


def _tax_summary(cfg: Config, amount: int) -> tuple[list[tuple[str, str]], int]:
    base, tax, total = calc_tax(amount, cfg.tax_mode, cfg.tax_rate)
    if cfg.tax_mode == "exclusive":
        return [("小計（税抜）", yen(base)), (f"消費税（{cfg.tax_rate}%）", yen(tax)),
                ("合計（税込）", yen(total))], total
    if cfg.tax_mode == "inclusive":
        return [("合計（税込）", yen(total)),
                (f"うち消費税（{cfg.tax_rate}%）", yen(tax))], total
    return [("合計", yen(total))], total


def _warnings(mj: MonthJobs) -> list[str]:
    """数えなかった予定のうち、確認が必要なもの（除外キーワードは意図どおりなので出さない）。"""
    return [f"{md(s.day)}「{s.title}」… {s.reason}"
            for s in mj.skipped if s.reason != "除外キーワード"]


def resolve_targets(words: list[str], cfg: Config) -> tuple[list[Property], str]:
    """明細書の対象物件。(物件リスト, 帳票に出す名前)。空なら全物件。"""
    if not words or words in (["全部"], ["全物件"], ["すべて"]):
        return list(cfg.properties), "全物件"
    if len(words) == 1:
        g = next((k for k in cfg.groups if normalize(k) == normalize(words[0])), None)
        if g:
            return [cfg.property_by_name(n) for n in cfg.groups[g]], g
    props, unknown = [], []
    for w in words:
        p = cfg.property_by_name(w)
        if p is None:
            unknown.append(w)
        elif p not in props:
            props.append(p)
    if unknown:
        raise ValueError("見つからない物件・グループ: " + "、".join(unknown))
    return props, "・".join(p.name for p in props)


ITEM_COLUMNS = [Column("品目", 0.50), Column("数量", 0.12, "right"),
                Column("単価", 0.17, "right"), Column("金額", 0.21, "right")]


def item_rows(jobs: list[Job], props: list[Property]) -> tuple[list[list[str]], int]:
    """請求書・明細書で共通の品目行。2行目に作業した日付を並べる。

    物件ごと・作業ごと・単価ごとに1行。通常の清掃を先に、特殊作業を後に並べる。
      物件A 清掃               13回  ¥8,000   ¥104,000
        11/1(日)・11/3(火)・…
      物件A ルームクリーニング   1回 ¥15,000   ¥15,000
        11/20(金)
    """
    rows, amount = [], 0
    for p in props:
        mine = [j for j in jobs if j.prop is p]
        keys = []
        for j in sorted(mine, key=lambda j: (j.work != DEFAULT_WORK, j.day)):
            if (j.work, j.price) not in keys:
                keys.append((j.work, j.price))
        for work, price in keys:
            days = [j.day for j in mine if (j.work, j.price) == (work, price)]
            item = f"{p.name} {work}\n" + "・".join(md_w(d) for d in days)
            rows.append([item, f"{len(days)}回", yen(price), yen(len(days) * price)])
            amount += len(days) * price
    return rows, amount


def build_statement(mj: MonthJobs, cfg: Config, words: list[str], today: date) -> Document:
    props, label = resolve_targets(words, cfg)
    names = {p.name for p in props}
    jobs = [j for j in mj.jobs if j.prop.name in names]

    rows, amount = item_rows(jobs, props)
    summary, total = _tax_summary(cfg, amount)

    client = cfg.client
    return Document(
        kind="statement",
        title="清掃明細書",
        recipient=str(client.get("name", "")),
        recipient_suffix=str(client.get("suffix", "御中")),
        issue_date=today,
        period=(mj.start, mj.end),
        issuer=cfg.issuer,
        lead=f"対象：{label}　作業 {len(jobs)}件",
        total_label="合計金額" + ("（税込）" if cfg.tax_mode != "none" else ""),
        total=total,
        columns=ITEM_COLUMNS,
        info=[("対象期間", period_text((mj.start, mj.end)))],
        rows=rows,
        summary=summary,
        warnings=_warnings(mj),
        filename=f"清掃明細書_{mj.year}-{mj.month:02d}_{label}",
    )


def _due_date(cfg: Config, mj: MonthJobs, today: date) -> date:
    rule = str(cfg.client.get("payment_due", "next_month_end"))
    if rule.startswith("days:"):
        return today + timedelta(days=int(rule.split(":", 1)[1]))
    y, m = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
    return date(y, m, calendar.monthrange(y, m)[1])


def build_invoice(mj: MonthJobs, cfg: Config, today: date) -> Document:
    rows, amount = item_rows(mj.jobs, cfg.properties)
    summary, total = _tax_summary(cfg, amount)

    client = cfg.client
    number = f"{client.get('invoice_prefix', 'INV')}-{mj.year}{mj.month:02d}"
    info = [("請求書番号", number), ("対象期間", period_text((mj.start, mj.end))),
            ("お支払期限", jdate(_due_date(cfg, mj, today)))]
    notes = []
    if cfg.issuer.get("bank"):
        notes.append(f"お振込先：{cfg.issuer['bank']}")
    notes.append("恐れ入りますが、振込手数料はご負担ください。")

    return Document(
        kind="invoice",
        title="請求書",
        recipient=str(client.get("name", "")),
        recipient_suffix=str(client.get("suffix", "御中")),
        issue_date=today,
        period=(mj.start, mj.end),
        issuer=cfg.issuer,
        lead=f"{mj.month}月分の民泊清掃業務について、下記のとおりご請求申し上げます。",
        total_label="ご請求金額" + ("（税込）" if cfg.tax_mode != "none" else ""),
        total=total,
        columns=ITEM_COLUMNS,
        rows=rows,
        summary=summary,
        number=number,
        info=info,
        notes=notes,
        warnings=_warnings(mj),
        filename=f"請求書_{mj.year}-{mj.month:02d}_{client.get('name', '')}",
    )


WITHHOLDING_RATE = 1021  # 10.21%（1回の支払いが100万円以下の部分）


def cleaners_in(mj: MonthJobs) -> list[str]:
    seen = []
    for j in mj.jobs:
        for c in j.cleaners:
            if c not in seen:
                seen.append(c)
    return seen


def build_payslip(mj: MonthJobs, cfg: Config, cleaner_name: str, today: date) -> Document:
    c = cfg.cleaner(cleaner_name)
    jobs = [j for j in mj.jobs if cleaner_name in j.cleaners]
    rows = [[md_w(j.day), j.item, yen(j.wage)] for j in jobs]
    gross = sum(j.wage for j in jobs)

    summary = [("支給額合計", yen(gross))]
    net = gross
    if c.withholding:
        wh = gross * WITHHOLDING_RATE // 10000
        summary.append(("源泉所得税（10.21%）", "-" + yen(wh)))
        net = gross - wh
        summary.append(("差引支給額", yen(net)))

    ps = cfg.payslip
    notes = []
    if ps.get("pay_day"):
        notes.append(f"お支払日：{ps['pay_day']}")
    unassigned = [j for j in mj.jobs if not j.cleaners]
    warnings = _warnings(mj) + [
        f"{md(j.day)}「{j.title}」… 担当者が決まっていない" for j in unassigned
    ] + [
        f"{md(j.day)}「{j.title}」… 賃金が書いていないので通常の {yen(j.wage)} で計算"
        for j in jobs if not j.wage_given
    ]
    return Document(
        kind="payslip",
        title=str(ps.get("title") or "賃金明細書"),
        recipient=c.display_name,
        recipient_suffix="様",
        issue_date=today,
        period=(mj.start, mj.end),
        issuer=cfg.issuer,
        lead=f"{mj.month}月分の作業 {len(jobs)}件について、下記のとおりお支払いいたします。",
        total_label="お支払額",
        total=net,
        columns=[Column("日付", 0.22, "center"), Column("内容", 0.50),
                 Column("金額", 0.28, "right")],
        rows=rows,
        summary=summary,
        info=[("対象期間", period_text((mj.start, mj.end)))],
        notes=notes,
        warnings=warnings,
        filename=f"{ps.get('title') or '賃金明細書'}_{mj.year}-{mj.month:02d}_{c.display_name}",
    )


# ────────────────────────────────────────────
# 「先月」「2026年11月」などの読み取り
# ────────────────────────────────────────────

def parse_month(words: list[str], today: date) -> tuple[int, int, list[str]]:
    """月の指定を取り出す。(年, 月, 残りの語)。指定がなければ先月。"""
    def shift(n: int) -> tuple[int, int]:
        idx = today.year * 12 + (today.month - 1) + n
        return idx // 12, idx % 12 + 1

    rest, ym = [], None
    for w in words:
        w2 = normalize(w)
        if ym is None:
            if w2 in ("今月",):
                ym = shift(0); continue
            if w2 in ("先月", "前月"):
                ym = shift(-1); continue
            if w2 in ("先々月",):
                ym = shift(-2); continue
            m = re.fullmatch(r"(\d{4})[年/\-.](\d{1,2})月?(分)?", w2)
            if m and 1 <= int(m.group(2)) <= 12:
                ym = (int(m.group(1)), int(m.group(2))); continue
            m = re.fullmatch(r"(\d{1,2})月(分)?", w2)
            if m and 1 <= int(m.group(1)) <= 12:
                mo = int(m.group(1))
                # 年が書いていない月は、今日から見て直近の過去（今月を含む）とみなす
                y = today.year if mo <= today.month else today.year - 1
                ym = (y, mo); continue
        rest.append(w)
    if ym is None:
        ym = shift(-1)
    return ym[0], ym[1], rest
