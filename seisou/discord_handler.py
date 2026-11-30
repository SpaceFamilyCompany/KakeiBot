"""Discord から明細書・請求書・賃金明細書を作るコマンド。

  明細 11月 物件A          … 物件ごとの明細書
  明細 11月 物件A 物件B    … 物件を組み合わせた明細書
  明細 11月 まとめ1        … seisou.yml の groups に登録した組み合わせ
  明細 11月                … 全物件
  請求書 11月              … 親会社への請求書
  賃金明細 11月 田中       … 清掃者ごとの賃金明細書（名前を省くと全員分）
  清掃ヘルプ               … 使い方

月を省くと先月分。まず確認用の画像を出し、ボタンで PDF / Excel を受け取る。
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
from datetime import date, datetime, timedelta, timezone

import discord

from . import config as cfgmod
from . import ledger, render
from .calendar_source import fetch_month

logger = logging.getLogger("kakeibo")
JST = timezone(timedelta(hours=9))

COMMANDS = {
    "明細": "statement", "明細書": "statement", "清掃明細": "statement",
    "請求書": "invoice",
    "賃金明細": "payslip", "賃金明細書": "payslip", "給与明細": "payslip", "支払明細": "payslip",
}
HELP_WORDS = {"清掃ヘルプ", "明細ヘルプ", "清掃help"}

HELP = (
    "🧹 **清掃の帳票コマンド**（月を省くと先月分）\n"
    "```\n"
    "明細 11月 物件A         物件ごとの明細書\n"
    "明細 11月 物件A 物件B   物件を組み合わせた明細書\n"
    "明細 11月 まとめ1       登録したグループの明細書\n"
    "明細 11月               全物件の明細書\n"
    "請求書 11月             親会社への請求書\n"
    "賃金明細 11月 田中      清掃者の賃金明細書（名前を省くと全員分）\n"
    "```\n"
    "月は「先月」「今月」「2026年11月」「2026/11」でも指定できます。\n"
    "確認用の画像が出たら、ボタンで PDF か Excel を受け取ってください。"
)

MAX_FILES = 10  # Discord で1回に添付できるファイル数


def _channel_ok(message: discord.Message) -> bool:
    allowed = os.getenv("SEISOU_CHANNEL_ID") or os.getenv("KAKEIBO_CHANNEL_ID") or ""
    ids = {int(x) for x in allowed.replace(" ", "").split(",") if x.isdigit()}
    return not ids or message.channel.id in ids


def _parse(text: str) -> tuple[str, list[str]] | None:
    words = text.replace("　", " ").split()
    if not words:
        return None
    kind = COMMANDS.get(words[0])
    return (kind, words[1:]) if kind else None


async def handle(message: discord.Message) -> bool:
    """清掃コマンドなら処理して True。それ以外は False を返して家計簿の処理に回す。"""
    text = (message.content or "").strip()
    if text in HELP_WORDS:
        if not _channel_ok(message):
            return False
        await message.channel.send(HELP)
        return True
    parsed = _parse(text)
    if not parsed or not _channel_ok(message):
        return False
    kind, words = parsed

    try:
        cfg = cfgmod.load()
    except cfgmod.ConfigError as e:
        await message.channel.send(f"⚠️ {e}")
        return True

    today = datetime.now(JST).date()
    year, month, rest = ledger.parse_month(words, today)

    async with message.channel.typing():
        try:
            events = await asyncio.to_thread(fetch_month, cfg.calendar_ids, year, month)
        except Exception as e:
            logger.exception("清掃: カレンダー取得に失敗")
            await message.channel.send(
                f"⚠️ Google カレンダーを読めませんでした（{type(e).__name__}）。\n"
                "GOOGLE_SERVICE_ACCOUNT_JSON の設定と、カレンダーがサービスアカウントに"
                "共有されているかを確認してください。")
            return True
        mj = ledger.build_jobs(events, year, month, cfg)

        try:
            docs = _build(kind, mj, cfg, rest, today)
        except ValueError as e:
            await message.channel.send(f"⚠️ {e}\n登録済み: " + "、".join(
                [p.name for p in cfg.properties] + list(cfg.groups)))
            return True
        if not docs:
            await message.channel.send(f"{year}年{month}月は、賃金明細を作る清掃の記録がありません。")
            return True

        pngs = await asyncio.to_thread(lambda: [render.to_png(d) for d in docs])

    files = [discord.File(io.BytesIO(p), filename=f"preview_{i + 1}.png")
             for i, p in enumerate(pngs[:MAX_FILES])]
    head = f"📄 **{year}年{month}月分 {docs[0].title}** の確認用画像です"
    if len(docs) > 1:
        head += f"（{len(docs)}人分）"
    if len(docs) > MAX_FILES:
        head += f"\n画像は最初の{MAX_FILES}件だけ表示しています。ファイルは全員分作ります。"
    head += "\n内容がよければ、下のボタンでファイルを受け取ってください。"
    view = IssueView(docs, message.author.id)
    view.message = await message.channel.send(head, files=files, view=view)
    return True


def _build(kind: str, mj: ledger.MonthJobs, cfg, rest: list[str],
           today: date) -> list[ledger.Document]:
    if kind == "statement":
        return [ledger.build_statement(mj, cfg, rest, today)]
    if kind == "invoice":
        return [ledger.build_invoice(mj, cfg, today)]
    names = rest or ledger.cleaners_in(mj)
    return [ledger.build_payslip(mj, cfg, n, today) for n in names]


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
