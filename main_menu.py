"""ボタンで操作できるメインメニュー。処理の中身は bot.py から受け取る。開いた人だけが使える。

actions は {キー: async 関数(channel, user)}。清掃の書類は documents(channel, user, 文) を呼ぶ。
"""

from __future__ import annotations

import logging
from datetime import date

import discord

logger = logging.getLogger("kakeibo")

TITLE = "🏠 **メニュー**\nボタンを押して選んでください。言葉やボイスメッセージでも頼めます。"
DOCUMENTS = [("明細", "清掃の明細書"), ("請求書", "請求書"), ("支払明細", "支払明細書（清掃者へ）")]

# (キー, 表示, 色, 段)
BUTTONS = [
    ("summary_this", "今月の収支", discord.ButtonStyle.primary, 0),
    ("summary_last", "先月の収支", discord.ButtonStyle.primary, 0),
    ("manual", "手入力", discord.ButtonStyle.secondary, 0),
    ("cleaning_docs", "清掃の書類", discord.ButtonStyle.success, 1),
    ("cleaning_year", "今年の清掃の売上", discord.ButtonStyle.success, 1),
    ("properties", "物件・会社の設定", discord.ButtonStyle.success, 1),
    ("schedule_week", "今週の予定", discord.ButtonStyle.secondary, 2),
    ("schedule_add", "予定を登録", discord.ButtonStyle.secondary, 2),
    ("accounting", "経理AIに相談", discord.ButtonStyle.primary, 3),
    ("profile", "事業の設定", discord.ButtonStyle.secondary, 3),
    ("help", "使い方", discord.ButtonStyle.secondary, 3),
]


def recent_months(today: date, count: int = 6) -> list[tuple[int, int]]:
    """今月から過去へ count か月。"""
    index = today.year * 12 + today.month - 1
    return [(i // 12, i % 12 + 1) for i in range(index, index - count, -1)]


class _Owned(discord.ui.View):
    def __init__(self, owner_id: int):
        super().__init__(timeout=30 * 60)
        self.owner_id = owner_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "このメニューは、開いた人だけが使えます。「メニュー」と送ると、自分のメニューが開きます。", ephemeral=True)
            return False
        return True


async def _run(interaction: discord.Interaction, work) -> None:
    await interaction.response.defer()
    try:
        await work(interaction.channel, interaction.user)
    except Exception:
        logger.exception("メニューの操作に失敗")
        await interaction.channel.send("⚠️ 処理できませんでした。もう一度試してください。")


class _Button(discord.ui.Button):
    def __init__(self, key: str, label: str, style: discord.ButtonStyle, row: int):
        super().__init__(label=label, style=style, row=row)
        self.key = key

    async def callback(self, interaction: discord.Interaction):
        view: MainMenu = self.view
        logger.info(f"🔘 メニュー: {self.label} user={interaction.user.id}")
        if self.key == "cleaning_docs":
            await interaction.response.send_message(
                "📄 作る書類と月を選んでください。", view=_DocumentPicker(view.owner_id, view.documents))
            return
        await _run(interaction, view.actions[self.key])


class MainMenu(_Owned):
    def __init__(self, owner_id: int, actions: dict, documents):
        super().__init__(owner_id)
        self.actions = actions
        self.documents = documents
        for key, label, style, row in BUTTONS:
            if key == "cleaning_docs" or key in actions:
                self.add_item(_Button(key, label, style, row))


class BackView(_Owned):
    """入力や経理モードの途中に出す「メニューに戻る」ボタン。"""

    def __init__(self, owner_id: int, back):
        super().__init__(owner_id)
        self.back = back

    @discord.ui.button(label="メニューに戻る", emoji="🏠", style=discord.ButtonStyle.secondary)
    async def go_back(self, interaction: discord.Interaction, button: discord.ui.Button):
        logger.info(f"🔘 メニューに戻る user={interaction.user.id}")
        await _run(interaction, self.back)


class _Choice(discord.ui.Select):
    def __init__(self, placeholder: str, options: list, row: int):
        super().__init__(placeholder=placeholder, row=row,
                         options=[discord.SelectOption(label=l, value=v) for v, l in options])

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer()


class _DocumentPicker(_Owned):
    def __init__(self, owner_id: int, documents):
        super().__init__(owner_id)
        self.documents = documents
        self.kind = _Choice("書類の種類", DOCUMENTS, 0)
        self.month = _Choice("月", [(f"{y}-{m}", f"{y}年{m}月") for y, m in recent_months(date.today())], 1)
        self.add_item(self.kind)
        self.add_item(self.month)

    @discord.ui.button(label="作る", style=discord.ButtonStyle.success, row=2)
    async def make(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self.kind.values or not self.month.values:
            await interaction.response.send_message("書類の種類と月を、両方選んでください。", ephemeral=True)
            return
        year, month = self.month.values[0].split("-")
        text = f"{year}年{month}月の{self.kind.values[0]}"
        logger.info(f"🔘 清掃の書類: {text} user={interaction.user.id}")
        await _run(interaction, lambda channel, user: self.documents(channel, user, text))
