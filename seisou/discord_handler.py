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

logger = logging.getLogger("kakeibo")
JST = timezone(timedelta(hours=9))

HELP_WORDS = {"清掃ヘルプ", "明細ヘルプ", "清掃help"}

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
    "確認用の画像が出たら、ボタンで PDF か Excel を受け取ってください。"
)

MAX_FILES = 10  # Discord で1回に添付できるファイル数


def _channel_ok(message: discord.Message) -> bool:
    allowed = os.getenv("SEISOU_CHANNEL_ID") or os.getenv("KAKEIBO_CHANNEL_ID") or ""
    ids = {int(x) for x in allowed.replace(" ", "").split(",") if x.isdigit()}
    return not ids or message.channel.id in ids


async def handle(message: discord.Message) -> bool:
    """清掃コマンドなら処理して True。それ以外は False を返して家計簿の処理に回す。"""
    text = (message.content or "").strip()
    if text in HELP_WORDS:
        if not _channel_ok(message):
            return False
        await message.channel.send(HELP)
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
