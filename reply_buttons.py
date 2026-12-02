"""Botの返信すべてにボタンを付ける。ボタンは、同じ言葉を文字で送ったのと同じように処理する。

押せるのは、話しかけた本人だけ。新しい返信が出たら、前の返信のボタンは使えない（古い「はい」で実行しないため）。
"""

from __future__ import annotations

import contextvars
import copy
import logging

import discord

logger = logging.getLogger("kakeibo")

# いま返事をしている相手の発言（on_message の中だけで入る。リマインダーなどには、ボタンを付けない）
_source: contextvars.ContextVar = contextvars.ContextVar("reply_source", default=None)
_latest: dict = {}          # (利用者, チャンネル) → 最後に出したボタンの組
_handler = None

YES, NO, DIFFERENT = "はい", "いいえ", "違う"
STYLES = {YES: discord.ButtonStyle.success, NO: discord.ButtonStyle.danger}


def choices_for(text: str) -> list[str]:
    """返信の文から、出すボタンを決める。"""
    if "「**はい**」" in text or "「はい」" in text:
        choices = [YES, NO]
        if "違う" in text:
            choices.append(DIFFERENT)
        if "「**修正**」" in text:
            choices.append("修正")
        return choices
    if "「**お店**」" in text:
        return ["お店", "個人", "キャンセル"]
    if "「**毎週**」" in text:
        return ["なし", "毎日", "毎週", "毎月"]
    if "「なし」" in text:
        return ["なし", "中止"]
    if "「スキップ」" in text:
        return ["スキップ"]
    if "「キャンセル」" in text:
        return ["キャンセル"]
    if "「中止」" in text:
        return ["中止"]
    # 聞き返し（「登録しますか？」など）にも、答えのボタンを出す
    if "ますか？" in text or "いいですか？" in text:
        return [YES, NO, DIFFERENT]
    return ["メニュー"]


class _Button(discord.ui.Button):
    def __init__(self, word: str):
        super().__init__(label=word, style=STYLES.get(word, discord.ButtonStyle.secondary))
        self.word = word

    async def callback(self, interaction: discord.Interaction):
        view = self.view
        source = view.source
        key = (source.author.id, source.channel.id)
        if interaction.user.id != source.author.id:
            await interaction.response.send_message("このボタンは、話しかけた人だけが使えます。", ephemeral=True)
            return
        if _latest.get(key) is not view:
            await interaction.response.send_message(
                "このボタンは古いので使えません。いちばん新しい返信から操作してください。", ephemeral=True)
            return
        logger.info(f"🔘 返信ボタン: {self.word} user={interaction.user.id}")
        if self.word == DIFFERENT:      # 確認待ちは残し、次の文を言い直しとして受け取る
            await interaction.response.send_message("違うところを、そのまま文字で送ってください。")
            return
        _latest.pop(key, None)          # 二度押しで二重に実行しない
        await interaction.response.defer()
        message = copy.copy(source)
        message.content = self.word
        message.attachments = []
        message.reference = None
        try:
            await _handler(message)
        except Exception:
            logger.exception("返信ボタンの操作に失敗")
            await source.channel.send("⚠️ 処理できませんでした。もう一度試してください。")


def begin(message) -> None:
    """on_message の最初に呼ぶ。このあとの返信には、この人が押せるボタンが付く。"""
    _source.set(message)


def install(handler) -> None:
    """handler は on_message。channel.send に、ボタンを付ける処理をはさむ。"""
    global _handler
    _handler = handler
    original = discord.abc.Messageable.send

    async def send(self, content=None, **kwargs):
        source = _source.get()
        text = "" if content is None else str(content)
        if source is None or not text or getattr(self, "id", None) != source.channel.id:
            return await original(self, content, **kwargs)
        view = kwargs.get("view")
        words = choices_for(text)
        if view is None:
            view = discord.ui.View(timeout=10 * 60)
        elif words == ["メニュー"]:      # メニューや「戻る」ボタンが、もう付いている
            return await original(self, content, **kwargs)
        view.source = source
        for word in words:
            view.add_item(_Button(word))
        kwargs["view"] = view
        sent = await original(self, content, **kwargs)
        _latest[(source.author.id, source.channel.id)] = view
        return sent

    discord.abc.Messageable.send = send
