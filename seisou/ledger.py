"""カレンダーの予定を清掃実績に変え、明細書・請求書・支払明細書の中身を組み立てる。

ここは Discord にも Google にも依存しない。テストしやすいように純粋な計算だけを置く。
"""

from __future__ import annotations

import calendar
import functools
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


@functools.lru_cache(maxsize=512)
def _key_re(key: str) -> re.Pattern:
    """物件名・別名を探す正規表現。

    - 空白の有無は気にしない（「Reef Stay」と「ReefStay」を同じに扱う）
    - 数字で始まる・終わる名前は、前後に数字が続く所では当てない
      （別名「01」が金額「10100」の中に当たらないように）
    """
    k = normalize(key)
    pat = r"\s*".join(re.escape(ch) for ch in k)
    if k[:1].isdigit():
        pat = r"(?<!\d)" + pat
    if k[-1:].isdigit():
        pat += r"(?!\d)"
    return re.compile(pat)


def split_work(title: str, prop: Property) -> tuple[str, int | None]:
    """タイトルから作業名と金額を取り出す。

    「物件A ルームクリーニング 15000」→ ("ルームクリーニング", 15000)
    「物件A」「物件A 清掃」          → ("清掃", None)
    金額が書いていなければ、通常の清掃として扱う。
    """
    t = unicodedata.normalize("NFKC", title)
    # 物件名を先に取り除く（物件名に含まれる数字を金額と取り違えないため）
    for key in prop.keys:
        m = _key_re(key).search(t.lower())
        if m:
            t = t[:m.start()] + " " + t[m.end():]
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
    t = unicodedata.normalize("NFKC", title).lower()
    best_len, found = 0, []
    for p in cfg.properties:
        hit = next((k for k in p.keys if _key_re(k).search(t)), None)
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
        work, price = split_work(title, prop)
        if price is None:                       # 通常の清掃：物件の単価
            job = Job(day, prop, title, DEFAULT_WORK, prop.price, prop.wage)
        else:                                   # 特殊作業：タイトルの金額、賃金は説明欄
            wage = _wage_from_description(ev.get("description", ""))
            job = Job(day, prop, title, work, price,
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


ITEM_COLUMNS = [Column("品目", 0.50), Column("数量", 0.12, "right"),
                Column("単価", 0.17, "right"), Column("金額", 0.21, "right")]


def item_rows(jobs: list[Job], props: list[Property],
              pay: bool = False) -> tuple[list[list[str]], int]:
    """請求書・明細書で共通の品目行。2行目に作業した日付を並べる。

    物件ごと・作業ごと・単価ごとに1行。通常の清掃を先に、特殊作業を後に並べる。
      物件A 清掃               13回  ¥8,000   ¥104,000
        11/1(日)・11/3(火)・…
      物件A ルームクリーニング   1回 ¥15,000   ¥15,000
        11/20(金)
    """
    rows, amount = [], 0
    unit = (lambda j: j.wage) if pay else (lambda j: j.price)
    for p in props:
        mine = [j for j in jobs if j.prop is p]
        keys = []
        for j in sorted(mine, key=lambda j: (j.work != DEFAULT_WORK, j.day)):
            if (j.work, unit(j)) not in keys:
                keys.append((j.work, unit(j)))
        for work, price in keys:
            days = [j.day for j in mine if (j.work, unit(j)) == (work, price)]
            item = f"{p.name} {work}\n" + "・".join(md_w(d) for d in days)
            rows.append([item, f"{len(days)}回", yen(price), yen(len(days) * price)])
            amount += len(days) * price
    return rows, amount


def build_statement(mj: MonthJobs, cfg: Config, props: list[Property], label: str,
                    today: date) -> Document:
    jobs = [j for j in mj.jobs if j.prop in props]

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
    # 翌月末は「対象月の翌月末」。11月分なら12月31日（発行日が12月でも1月末にしない）
    y, m = (mj.year + 1, 1) if mj.month == 12 else (mj.year, mj.month + 1)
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


def cleaner_of(props: list[Property]) -> str:
    """選んだ物件の担当者がひとりに決まればその名前、決まらなければ空。"""
    names = {p.cleaner for p in props}
    return names.pop() if len(names) == 1 else ""


def payslip_sets(mj: MonthJobs, cfg: Config) -> list[tuple[list[Property], str]]:
    """「全員分」のとき、担当者ごとに物件をまとめる。担当が未設定の物件は1枚にまとめる。"""
    by = {}
    for p in cfg.properties:
        if any(j.prop is p for j in mj.jobs):
            by.setdefault(p.cleaner, []).append(p)
    return [(ps, name or "担当未設定") for name, ps in by.items()]


def build_payslip(mj: MonthJobs, cfg: Config, props: list[Property], label: str,
                  today: date) -> Document:
    """委託先に渡す支払明細。対象は物件（担当者は物件ごとに決まっている）。"""
    jobs = [j for j in mj.jobs if j.prop in props]
    rows, gross = item_rows(jobs, props, pay=True)
    name = cleaner_of(props)
    c = cfg.cleaner(name) if name else None

    summary = [("支給額合計", yen(gross))]
    net = gross
    if c and c.withholding:
        wh = gross * WITHHOLDING_RATE // 10000
        summary.append(("源泉所得税（10.21%）", "-" + yen(wh)))
        net = gross - wh
        summary.append(("差引支給額", yen(net)))

    ps = cfg.payslip
    title = str(ps.get("title") or "支払明細書")
    notes = []
    if ps.get("pay_day"):
        notes.append(f"お支払日：{ps['pay_day']}")
    warnings = _warnings(mj) + [
        f"{md(j.day)}「{j.title}」… 賃金が書いていないので通常の {yen(j.wage)} で計算"
        for j in jobs if not j.wage_given
    ]
    if not c:
        warnings.append("宛名が決まりません（物件の cleaner が未設定か、担当者が混在）。宛名は空欄です")
    recipient = c.display_name if c else ""
    return Document(
        kind="payslip",
        title=title,
        recipient=recipient or "　" * 6,
        recipient_suffix="様",
        issue_date=today,
        period=(mj.start, mj.end),
        issuer=cfg.issuer,
        lead=f"対象：{label}　作業 {len(jobs)}件",
        total_label="お支払額",
        total=net,
        columns=ITEM_COLUMNS,
        rows=rows,
        summary=summary,
        info=[("対象期間", period_text((mj.start, mj.end)))],
        notes=notes,
        warnings=warnings,
        filename=f"{title}_{mj.year}-{mj.month:02d}_{recipient or label}",
    )


# ────────────────────────────────────────────
# Discord の頼み方（「物件Aと物件Cの合計の支払明細出して」など）を読む
# ────────────────────────────────────────────

@dataclass
class Request:
    kind: str                       # statement / invoice / payslip
    year: int
    month: int
    targets: list[tuple[list[Property], str]]   # (物件, 帳票に出す名前) を帳票の枚数ぶん
    unknown: str = ""               # 読み取れなかった言葉（打ち間違いの物件名など）


PAY_WORDS = ("支払", "賃金", "給与", "給料", "報酬", "委託")
# 物件名・月・帳票名を取り除いたあとに残ってよい言葉
_FILLER = re.compile(
    r"明細書?|請求書?|支払い?|賃金|給与|給料|報酬|委託|清掃|"
    r"合計|合算|まとめて|まとめ|一緒に|分|の|と|や|\+|＋|、|,|・|/|&|"
    r"を|で|に|は|が|も|さん|様|くん|ちゃん|"
    r"出して|だして|作って|つくって|出力|発行|作成|ください|下さい|お願い|おねがい|"
    r"します|して|する|くれ|ほしい|欲しい|頼む|たのむ|見せて|"
    r"全部|全物件|すべて|全て|全員|みんな|"
    r"[。．.!！?？\s]")
_MONTH = re.compile(
    r"(\d{4})[年/\-.](\d{1,2})月?|(\d{1,2})月|(先々月|先月|前月|今月)")


def _find_month(text: str, today: date) -> tuple[tuple[int, int] | None, str]:
    m = _MONTH.search(text)
    if not m:
        return None, text
    rest = text[:m.start()] + " " + text[m.end():]
    if m.group(4):
        n = {"今月": 0, "先月": -1, "前月": -1, "先々月": -2}[m.group(4)]
        idx = today.year * 12 + today.month - 1 + n
        return (idx // 12, idx % 12 + 1), rest
    if m.group(1):
        y, mo = int(m.group(1)), int(m.group(2))
    else:
        mo = int(m.group(3))
        y = today.year if mo <= today.month else today.year - 1
    if not 1 <= mo <= 12:
        return None, text
    return (y, mo), rest


def parse_request(text: str, cfg: Config, today: date) -> Request | None:
    """帳票の依頼でなければ None。"""
    # 音声入力の「物件 A」のような空白を気にしないよう、空白を除いて比べる
    t = normalize(text)
    # 「給料15万入った」のような家計簿の入力を横取りしないよう、
    # 「請求書」か「明細」が入っているときだけ帳票の依頼とみなす
    if "請求書" in t:
        kind = "invoice"
    elif "明細" in t:
        kind = "payslip" if any(w in t for w in PAY_WORDS) else "statement"
    else:
        return None

    # 物件名・別名・グループ名・担当者名を、長い順に探して取り除く
    names: list[tuple[str, list[Property], str]] = []
    for p in cfg.properties:
        for k in [p.name, *p.aliases]:
            names.append((k, [p], p.name))
    for g, members in cfg.groups.items():
        names.append((g, [cfg.property_by_name(m) for m in members], g))
    people = {p.cleaner for p in cfg.properties if p.cleaner}
    for person in people:
        props = [p for p in cfg.properties if p.cleaner == person]
        names.append((person, props, f"{person} 担当分"))
        full = cfg.cleaner(person).full_name
        if full:
            names.append((full, props, f"{person} 担当分"))
    names.sort(key=lambda x: len(x[0]), reverse=True)

    found: list[tuple[int, list[Property], str]] = []
    for key, props, label in names:
        k = normalize(key)
        while k and k in t:
            i = t.index(k)
            found.append((i, props, label))
            t = t[:i] + " " * len(k) + t[i + len(k):]
    found.sort(key=lambda x: x[0])

    ym, t = _find_month(t, today)
    if ym is None:
        idx = today.year * 12 + today.month - 2
        ym = (idx // 12, idx % 12 + 1)
    unknown = _FILLER.sub(" ", t).split()

    if kind == "invoice":
        targets = [(list(cfg.properties), "全物件")]
    elif found:
        props, labels = [], []
        for _, ps, label in found:
            for p in ps:
                if p not in props:
                    props.append(p)
            if label not in labels:
                labels.append(label)
        # 選んだ物件の並びは設定ファイルの順にそろえる
        props.sort(key=cfg.properties.index)
        targets = [(props, "・".join(labels))]
    elif kind == "payslip":
        targets = []                 # 物件の指定なし → 担当者ごとに全員分（呼び出し側で展開）
    else:
        targets = [(list(cfg.properties), "全物件")]
    return Request(kind, ym[0], ym[1], targets, "".join(unknown))
