"""Discord から明細書・請求書・支払明細書を作る。

決まった書式ではなく、ふだんの言い方で頼めばよい。
  「物件Aと物件Bの合計の明細書出して」 … 親会社向けの明細書（請求単価）
  「11月の物件Cの明細」                 … 物件ごとの明細書
  「物件Aと物件Bの支払明細出して」       … 委託先に渡す支払明細書（賃金）
  「田中さんの支払明細」                 … 田中さん担当の物件をまとめた支払明細書
  「支払明細 全員分」                    … 担当者ごとに全員分
  「請求書 11月」                        … 親会社への請求書（全物件）
  「清掃ヘルプ」                         … 使い方

月を省くと先月分。まず確認用の画像を出し、ボタンで PDF / Excel を受け取る。
"""

from __future__ import annotations

import asyncio
import calendar
import io
import logging
import os
from datetime import date, datetime, timedelta, timezone

import discord

from ical_source import IcalError, explain_empty
from ical_source import is_configured as ical_configured

from . import config as cfgmod
from . import ledger, render
from .calendar_source import fetch_month
from .menu import open_menu

logger = logging.getLogger("kakeibo")
JST = timezone(timedelta(hours=9))

HELP_WORDS = {"清掃ヘルプ", "明細ヘルプ", "清掃help"}
MENU_WORDS = {"設定メニュー", "物件設定", "物件の設定", "物件メニュー", "単価設定"}

HELP = (
    "🧹 **清掃の帳票**（月を省くと先月分）\n"
    "ふだんの言い方で頼めます。例：\n"
    "```\n"
    "物件Aと物件Bの合計の明細書出して   親会社向けの明細書\n"
    "11月の物件Cの明細                 物件ごとの明細書\n"
    "物件Aと物件Bの支払明細出して       委託先に渡す支払明細書\n"
    "田中さんの支払明細                 担当物件をまとめた支払明細書\n"
    "支払明細 全員分                   担当者ごとに全員分\n"
    "請求書 11月                       親会社への請求書\n"
    "```\n"
    "「支払・賃金・給与・報酬・委託」が入っていれば支払明細書、なければ親会社向けの明細書です。\n"
    "月は「先月」「今月」「11月」「2026年11月」「2026/11」で指定できます。\n"
    "確認用の画像が出たら、ボタンで PDF か Excel を受け取ってください。\n"
    "物件の追加・金額の変更・削除は「物件設定」と送ってください。"
)

MAX_FILES = 10  # Discord で1回に添付できるファイル数


def _channel_ok(message: discord.Message) -> bool:
    allowed = os.getenv("SEISOU_CHANNEL_ID") or os.getenv("KAKEIBO_CHANNEL_ID") or ""
    ids = {int(x) for x in allowed.replace(" ", "").split(",") if x.isdigit()}
    return not ids or message.channel.id in ids


def data_for_ai(today: date, past_days: int = 90, future_days: int = 31, max_events: int = 250) -> str:
    """経理AIに渡す、清掃の売上（今年・月別・物件別）と予定の一覧。同期関数なので to_thread で呼ぶこと。"""
    lines = []
    try:
        cfg = cfgmod.load()
        events = _fetch_range(cfg, today.year, 1, 12)
    except Exception as e:  # 読めないことも、AIに正しく伝える
        logger.warning(f"経理AI用のカレンダー取得に失敗: {type(e).__name__}")
        return "カレンダー：読み取れませんでした。"
    lines.append(f"清掃の売上（{today.year}年。予定表の予定×単価。ランドリー代・備品代は含まない）")
    total_n = total_a = 0
    for m in range(1, 13):
        jobs = ledger.build_jobs(events, today.year, m, cfg).jobs
        if not jobs:
            continue
        per = {}
        for j in jobs:
            n, a = per.get(j.prop.name, (0, 0))
            per[j.prop.name] = (n + 1, a + j.price)
        amount = sum(a for _, a in per.values())
        total_n, total_a = total_n + len(jobs), total_a + amount
        state = "予定を含む" if (today.year, m) >= (today.year, today.month) else "実績"
        lines.append(f"{m}月（{state}）：{len(jobs)}件 {ledger.yen(amount)}／"
                     + "、".join(f"{k} {n}件 {ledger.yen(a)}" for k, (n, a) in per.items()))
    lines.append(f"合計：{total_n}件 {ledger.yen(total_a)}（税の扱い：{cfg.tax_mode}）")
    zero = [p.name for p in cfg.properties if not p.price]
    if zero:
        lines.append("単価が未入力（金額は0円で計算）：" + "、".join(zero))
    first, last = today - timedelta(days=past_days), today + timedelta(days=future_days)
    near = [e for e in events if first <= e["day"] <= last]
    lines.append(f"予定の一覧（{first}〜{last}。年をまたぐ分は含まない。{len(near)}件）")
    lines += [f"{e['day']} {str(e.get('title') or '')[:60]}" for e in sorted(near, key=lambda e: e["day"])[-max_events:]]
    return "\n".join(lines)


async def handle_menu(message: discord.Message) -> bool:
    if not _channel_ok(message):
        return False
    await open_menu(message)
    return True


def _fetch_range(cfg, year: int, m1: int, m2: int) -> list[dict]:
    """期間の予定をまとめて取る（同期関数）。iCal なら1回、そうでなければ月ごと。"""
    if ical_configured():
        import ical_source

        last = calendar.monthrange(year, m2)[1]
        found = ical_source.fetch(date(year, m1, 1), date(year, m2, last))
        return [{k: e[k] for k in ("day", "title", "description")} for e in found]
    out = []
    for m in range(m1, m2 + 1):
        out += fetch_month(cfg.calendar_ids, year, m)
    return out


async def summarize(message: discord.Message, intent: dict) -> bool:
    """期間の清掃の回数と売上を、物件別・月別に集計して文で返す（読むだけ）。"""
    if not _channel_ok(message):
        return False
    try:
        cfg = cfgmod.load()
    except cfgmod.ConfigError as e:
        await message.channel.send(f"⚠️ {e}")
        return True
    today = datetime.now(JST).date()
    year, m1, m2 = intent["year"], intent["month"], intent["month_to"]
    if not 2000 <= year <= 2100 or not 1 <= m1 <= m2 <= 12:
        await message.channel.send("❓ 期間を読み取れませんでした。例：「今年の売り上げ」「1月から10月までの売上」")
        return True

    target = intent["target"].strip()
    if target:
        req = ledger.parse_request(f"{year}年{m1}月の{target}の明細", cfg, today)
        if req is None or req.unknown or not req.targets:
            await message.channel.send(
                f"⚠️ 「{req.unknown if req and req.unknown else target}」が分かりませんでした。\n"
                "登録済み: " + "、".join([p.name for p in cfg.properties] + list(cfg.groups)))
            return True
        wanted = [p for ps, _ in req.targets for p in ps]
        label = req.targets[0][1] if len(req.targets) == 1 else "・".join(l for _, l in req.targets)
    else:
        wanted, label = list(cfg.properties), "全物件"

    async with message.channel.typing():
        try:
            events = await asyncio.to_thread(_fetch_range, cfg, year, m1, m2)
        except IcalError as e:
            logger.warning(f"清掃集計: カレンダー取得に失敗: {e}")
            await message.channel.send(f"⚠️ {e}")
            return True
        except Exception as e:
            logger.exception("清掃集計: カレンダー取得に失敗")
            await message.channel.send(f"⚠️ カレンダーを読めませんでした（{type(e).__name__}）。")
            return True

    per_month, per_prop, unchecked, total_jobs = {}, {}, 0, 0
    for m in range(m1, m2 + 1):
        mj = ledger.build_jobs(events, year, m, cfg)
        unchecked += len([s for s in mj.skipped if s.reason != "除外キーワード"])
        for j in mj.jobs:
            if j.prop not in wanted:
                continue
            total_jobs += 1
            n, amt = per_month.get(m, (0, 0))
            per_month[m] = (n + 1, amt + j.price)
            n, amt = per_prop.get(j.prop.name, (0, 0))
            per_prop[j.prop.name] = (n + 1, amt + j.price)

    period = f"{year}年{m1}月" if m1 == m2 else f"{year}年{m1}〜{m2}月"
    if not total_jobs:
        lines = [f"{period}（{label}）は、対象の清掃の記録がありません。", "【考えられる原因】"]
        if not events:
            lines += await asyncio.to_thread(explain_empty, year, m2, today)
        else:
            lines.append(f"・期間内に予定は{len(events)}件ありますが、{label}の物件名に一致する予定がありません。")
        await message.channel.send("\n".join(lines)[:1900])
        return True

    amount = sum(a for _, a in per_prop.values())
    base, tax, total = ledger.calc_tax(amount, cfg.tax_mode, cfg.tax_rate)
    lines = [f"📊 **{period}の清掃**（{label}）", f"回数：**{total_jobs}回**"]
    if cfg.tax_mode == "exclusive":
        lines.append(f"売上：**{ledger.yen(total)}**（税込。税抜 {ledger.yen(base)}）")
    elif cfg.tax_mode == "inclusive":
        lines.append(f"売上：**{ledger.yen(total)}**（税込。うち消費税 {ledger.yen(tax)}）")
    else:
        lines.append(f"売上：**{ledger.yen(total)}**")
    lines.append("月別：" + " / ".join(f"{m}月 {n}回 {ledger.yen(a)}" for m, (n, a) in per_month.items()))
    lines.append("物件別：" + " / ".join(f"{k} {n}回 {ledger.yen(a)}" for k, (n, a) in per_prop.items()))
    zero = [p.name for p in wanted if p.price == 0 and p.name in per_prop]
    if zero:
        lines.append("⚠️ 単価が未入力の物件は、金額が0円で数えています：" + "、".join(zero))
    if unchecked:
        lines.append(f"⚠️ 物件名に一致せず数えなかった予定が{unchecked}件あります。")
    lines.append("※ ランドリー代・備品購入代は含みません。同じ予定は1回と数えます。")

    # 画像（確認用）とボタン（PDF・Excel）にする。作れなかったときは文章だけ送る
    try:
        doc = _summary_document(cfg, today, year, m1, m2, label, per_month, per_prop, wanted, total, total_jobs)
        png = await asyncio.to_thread(render.to_png, doc)
    except Exception:
        logger.exception("清掃集計: 画像を作れませんでした")
        await message.channel.send("\n".join(lines)[:1900])
        return True
    head = f"📊 **{period}の清掃の集計**（{label}）の確認用画像です\n内容がよければ、下のボタンでファイルを受け取ってください。"
    if zero:
        head += "\n⚠️ 単価が未入力の物件は、金額が0円です：" + "、".join(zero)
    view = IssueView([doc], message.author.id)
    view.message = await message.channel.send(head, file=discord.File(io.BytesIO(png), filename="summary.png"), view=view)
    return True


def _summary_document(cfg, today, year, m1, m2, label, per_month, per_prop, wanted, total, total_jobs) -> ledger.Document:
    """集計を、明細書と同じ形の帳票にする。"""
    price_of = {p.name: p.price for p in wanted}
    rows = [[name, f"{n}", ledger.yen(price_of[name]) if price_of.get(name) else "－", ledger.yen(a)]
            for name, (n, a) in per_prop.items()]
    summary, grand = ledger._tax_summary(cfg, sum(a for _, a in per_prop.values()))
    last = calendar.monthrange(year, m2)[1]
    period = (date(year, m1, 1), date(year, m2, last))
    notes = ["月別：" + " / ".join(f"{m}月 {n}回 {ledger.yen(a)}" for m, (n, a) in per_month.items()),
             "ランドリー代・備品購入代は含みません。"]
    client = cfg.client
    return ledger.Document(
        kind="statement", title="清掃の売上集計",
        recipient=str(client.get("name", "")), recipient_suffix=str(client.get("suffix", "御中")),
        issue_date=today, period=period, issuer=cfg.issuer,
        lead=f"対象：{label}　作業 {total_jobs}件",
        total_label="合計金額" + ("（税込）" if cfg.tax_mode != "none" else ""), total=grand,
        columns=ledger.ITEM_COLUMNS, info=[("対象期間", ledger.period_text(period))],
        rows=rows, summary=summary, notes=notes,
        filename=f"清掃集計_{year}年{m1}-{m2}月_{_safe(label)}")


async def handle(message: discord.Message, defer_unknown: bool = False) -> bool:
    """清掃コマンドなら処理して True。それ以外は False を返して家計簿の処理に回す。
    defer_unknown=True のとき、読み取れない言葉があれば処理せず False を返す（受付AIに任せる）。"""
    text = (message.content or "").strip()
    if text in HELP_WORDS:
        if not _channel_ok(message):
            return False
        await message.channel.send(HELP)
        return True
    if text in MENU_WORDS:
        if not _channel_ok(message):
            return False
        await open_menu(message)
        return True
    if ("明細" not in text and "請求書" not in text) or not _channel_ok(message):
        return False

    try:
        cfg = cfgmod.load()
    except cfgmod.ConfigError as e:
        logger.warning(f"清掃: 設定エラー: {e}")
        await message.channel.send(f"⚠️ {e}")
        return True

    today = datetime.now(JST).date()
    req = ledger.parse_request(text, cfg, today)
    if req is None:
        return False
    if req.unknown:
        if defer_unknown:
            return False
        await message.channel.send(
            f"⚠️ 「{req.unknown}」が分かりませんでした。物件名・グループ名・担当者名を確認してください。\n"
            "登録済み: " + "、".join([p.name for p in cfg.properties] + list(cfg.groups)))
        return True
    year, month = req.year, req.month

    async with message.channel.typing():
        try:
            events = await asyncio.to_thread(fetch_month, cfg.calendar_ids, year, month)
        except IcalError as e:
            logger.warning(f"清掃: カレンダー取得に失敗: {e}")
            await message.channel.send(f"⚠️ {e}")
            return True
        except Exception as e:
            logger.exception("清掃: カレンダー取得に失敗")
            await message.channel.send(
                f"⚠️ Google カレンダーを読めませんでした（{type(e).__name__}）。\n"
                "GOOGLE_SERVICE_ACCOUNT_JSON の設定と、カレンダーがサービスアカウントに"
                "共有されているかを確認してください。")
            return True
        mj = ledger.build_jobs(events, year, month, cfg)
        wanted = list(cfg.properties) if (req.kind == "invoice" or not req.targets) else [p for ps, _ in req.targets for p in ps]
        if not any(j.prop in wanted for j in mj.jobs):
            lines = [f"{year}年{month}月は、対象の作業の記録がありません。", "【考えられる原因】"]
            if not events:
                if ical_configured():
                    lines += await asyncio.to_thread(explain_empty, year, month, today)
                else:
                    lines.append(f"・Googleカレンダーに、{year}年{month}月の予定がありません（または読み取れていません）。")
            elif not mj.jobs:
                lines.append(f"・カレンダーに{len(events)}件の予定がありますが、物件名（seisou.yml）に一致する予定がありません。"
                             "物件名か別の書き方を、seisou.yml に追加してください。")
            else:
                names = "・".join(p.name for p in wanted[:5])
                lines.append(f"・{names}の予定はありません。ほかの物件の予定は{len(mj.jobs)}件あります。"
                             "予定名に物件名が入っているかを確認してください。")
            await message.channel.send("\n".join(lines))
            return True

        docs = _build(req, mj, cfg, today)
        if not docs:
            await message.channel.send(f"{year}年{month}月は、対象の作業の記録がありません。")
            return True

        pngs = await asyncio.to_thread(lambda: [render.to_png(d) for d in docs])

    files = [discord.File(io.BytesIO(p), filename=f"preview_{i + 1}.png")
             for i, p in enumerate(pngs[:MAX_FILES])]
    head = f"📄 **{year}年{month}月分 {docs[0].title}** の確認用画像です"
    if len(docs) > 1:
        head += f"（{len(docs)}枚）"
    if len(docs) > MAX_FILES:
        head += f"\n画像は最初の{MAX_FILES}件だけ表示しています。ファイルは全員分作ります。"
    head += "\n内容がよければ、下のボタンでファイルを受け取ってください。"
    view = IssueView(docs, message.author.id)
    view.message = await message.channel.send(head, files=files, view=view)
    return True


def _build(req: ledger.Request, mj: ledger.MonthJobs, cfg,
           today: date) -> list[ledger.Document]:
    if req.kind == "invoice":
        return [ledger.build_invoice(mj, cfg, today)]
    if req.kind == "statement":
        return [ledger.build_statement(mj, cfg, ps, label, today) for ps, label in req.targets]
    sets = req.targets or ledger.payslip_sets(mj, cfg)
    return [ledger.build_payslip(mj, cfg, ps, label, today) for ps, label in sets]


class IssueView(discord.ui.View):
    """確認画像の下に出すボタン。押した人にファイルを渡す。"""

    def __init__(self, docs: list[ledger.Document], owner_id: int):
        super().__init__(timeout=30 * 60)
        self.docs = docs
        self.owner_id = owner_id
        self.message: discord.Message | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "このボタンはコマンドを送った人だけが使えます。", ephemeral=True)
            return False
        return True

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(view=None)
            except discord.HTTPException:
                pass

    async def _send(self, interaction: discord.Interaction, kinds: tuple[str, ...]):
        await interaction.response.defer(thinking=True)

        def make():
            out = []
            for d in self.docs:
                if "pdf" in kinds:
                    out.append((f"{d.filename}.pdf", render.to_pdf(d)))
                if "xlsx" in kinds:
                    out.append((f"{d.filename}.xlsx", render.to_xlsx(d)))
            return out

        try:
            blobs = await asyncio.to_thread(make)
        except Exception:
            logger.exception("清掃: 帳票の書き出しに失敗")
            await interaction.followup.send("⚠️ ファイルを作れませんでした。ログを確認してください。")
            return
        for i in range(0, len(blobs), MAX_FILES):
            chunk = blobs[i:i + MAX_FILES]
            await interaction.followup.send(
                files=[discord.File(io.BytesIO(b), filename=_safe(n)) for n, b in chunk])

    @discord.ui.button(label="PDF", style=discord.ButtonStyle.primary, emoji="📄")
    async def pdf(self, interaction: discord.Interaction, _):
        await self._send(interaction, ("pdf",))

    @discord.ui.button(label="Excel", style=discord.ButtonStyle.success, emoji="📊")
    async def xlsx(self, interaction: discord.Interaction, _):
        await self._send(interaction, ("xlsx",))

    @discord.ui.button(label="両方", style=discord.ButtonStyle.secondary)
    async def both(self, interaction: discord.Interaction, _):
        await self._send(interaction, ("pdf", "xlsx"))


def _safe(name: str) -> str:
    for ch in '\\/:*?"<>|':
        name = name.replace(ch, "_")
    return name
