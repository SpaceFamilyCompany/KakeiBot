"""Discord の「物件設定」メニュー（ボタンと入力欄）。開いた人だけが操作できる。"""

from __future__ import annotations

import logging

import discord

from . import config as cfgmod
from . import editor

logger = logging.getLogger("kakeibo")


def listing() -> str:
    cfg = cfgmod.load()
    lines = ["🏠 **物件設定**（単価は請求する額、支払額は清掃者に払う額）"]
    for p in cfg.properties:
        alias = f"（別の書き方：{'、'.join(p.aliases)}）" if p.aliases else ""
        price = f"¥{p.price:,}" if p.price else "未入力"
        wage = f"¥{p.wage:,}" if p.wage else "未入力"
        lines.append(f"・{p.name}：単価 {price} / 支払額 {wage}{alias}")
    lines.append("下のボタンで、物件の追加・変更・削除と、会社情報・請求先の入力ができます。")
    return "\n".join(lines)[:1900]


class _Owned(discord.ui.View):
    def __init__(self, owner_id: int):
        super().__init__(timeout=10 * 60)
        self.owner_id = owner_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("このメニューは、開いた人だけが使えます。", ephemeral=True)
            return False
        return True


async def _apply(interaction: discord.Interaction, work) -> None:
    try:
        result = work()
    except cfgmod.ConfigError as e:
        await interaction.response.send_message(f"⚠️ {e}")
        return
    except OSError:
        logger.exception("物件設定: 保存に失敗")
        await interaction.response.send_message("⚠️ 保存できませんでした。")
        return
    logger.info(f"🏠 物件設定: {' '.join(result.split())[:160]}")
    await interaction.response.send_message(result)


class PropertyModal(discord.ui.Modal):
    """追加（name=None）と変更の入力欄。"""

    def __init__(self, prop=None):
        super().__init__(title="物件の追加" if prop is None else f"{prop.name} の変更"[:45])
        self.prop = prop
        if prop is None:
            self.name_input = discord.ui.TextInput(label="物件名（予定名に入る言葉）", max_length=editor.MAX_NAME)
            self.add_item(self.name_input)
        self.price = discord.ui.TextInput(label="単価（円・税込）", max_length=10,
                                          default=str(prop.price) if prop else None)
        self.wage = discord.ui.TextInput(label="清掃者への支払額（円）", max_length=10, required=False,
                                         default=str(prop.wage) if prop else None)
        self.aliases = discord.ui.TextInput(label="別の書き方（カンマ区切り・省略可）", required=False, max_length=200,
                                            default="、".join(prop.aliases) if prop and prop.aliases else None)
        for item in (self.price, self.wage, self.aliases):
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction):
        if self.prop is None:
            await _apply(interaction, lambda: editor.add_property(
                self.name_input.value, self.price.value, self.wage.value, self.aliases.value))
        else:
            await _apply(interaction, lambda: editor.update_property(
                self.prop.name, self.price.value, self.wage.value, self.aliases.value))


class InfoModal(discord.ui.Modal):
    """会社情報（issuer）と請求先（client）の入力欄。今の値は、入力欄の中にだけ出る。"""

    def __init__(self, section: str):
        super().__init__(title=editor.INFO_TITLES[section])
        self.section = section
        current = editor.read_info(section)
        self.inputs = {}
        for key, label in editor.INFO_FIELDS[section]:
            self.inputs[key] = discord.ui.TextInput(label=label, required=False, max_length=200,
                                                    default=current[key][:200] or None)
            self.add_item(self.inputs[key])

    async def on_submit(self, interaction: discord.Interaction):
        await _apply(interaction, lambda: editor.update_info(
            self.section, {k: i.value for k, i in self.inputs.items()}))


async def _open_info(interaction: discord.Interaction, section: str) -> None:
    try:
        modal = InfoModal(section)
    except cfgmod.ConfigError as e:
        await interaction.response.send_message(f"⚠️ {e}")
        return
    await interaction.response.send_modal(modal)


class _Picker(discord.ui.Select):
    def __init__(self, action: str):
        self.action = action
        names = [p.name for p in cfgmod.load().properties][:25]
        super().__init__(placeholder="物件を選んでください",
                         options=[discord.SelectOption(label=n[:100], value=n[:100]) for n in names])

    async def callback(self, interaction: discord.Interaction):
        name = self.values[0]
        prop = next((p for p in cfgmod.load().properties if p.name == name), None)
        if prop is None:
            await interaction.response.send_message("⚠️ その物件は、もうありません。")
        elif self.action == "edit":
            await interaction.response.send_modal(PropertyModal(prop))
        else:
            await interaction.response.send_message(
                f"物件「{name}」を削除しますか？\n削除すると、過去の予定もこの物件として数えなくなります。",
                view=_ConfirmDelete(interaction.user.id, name))


class _PickView(_Owned):
    def __init__(self, owner_id: int, action: str):
        super().__init__(owner_id)
        self.add_item(_Picker(action))


class _ConfirmDelete(_Owned):
    def __init__(self, owner_id: int, name: str):
        super().__init__(owner_id)
        self.name = name

    @discord.ui.button(label="削除する", style=discord.ButtonStyle.danger)
    async def yes(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        await _apply(interaction, lambda: editor.delete_property(self.name))

    @discord.ui.button(label="やめる", style=discord.ButtonStyle.secondary)
    async def no(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        await interaction.response.send_message("❌ 削除しませんでした。")


class PropertyMenu(_Owned):
    @discord.ui.button(label="金額を変える", style=discord.ButtonStyle.primary)
    async def edit(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message("変える物件：", view=_PickView(self.owner_id, "edit"))

    @discord.ui.button(label="物件を追加", style=discord.ButtonStyle.success)
    async def add(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(PropertyModal())

    @discord.ui.button(label="物件を削除", style=discord.ButtonStyle.danger)
    async def delete(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message("削除する物件：", view=_PickView(self.owner_id, "delete"))

    @discord.ui.button(label="会社情報", style=discord.ButtonStyle.primary, row=1)
    async def issuer(self, interaction: discord.Interaction, button: discord.ui.Button):
        await _open_info(interaction, "issuer")

    @discord.ui.button(label="請求先", style=discord.ButtonStyle.primary, row=1)
    async def client(self, interaction: discord.Interaction, button: discord.ui.Button):
        await _open_info(interaction, "client")

    @discord.ui.button(label="一覧を更新", style=discord.ButtonStyle.secondary)
    async def refresh(self, interaction: discord.Interaction, button: discord.ui.Button):
        try:
            await interaction.response.send_message(listing(), view=PropertyMenu(self.owner_id))
        except cfgmod.ConfigError as e:
            await interaction.response.send_message(f"⚠️ {e}")


async def open_menu(message: discord.Message) -> None:
    try:
        text = listing()
    except cfgmod.ConfigError as e:
        await message.channel.send(f"⚠️ {e}")
        return
    await message.channel.send(text, view=PropertyMenu(message.author.id))
