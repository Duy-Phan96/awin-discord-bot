"""Private Discord menus. A panel loads its data, then replaces the message it belongs to."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import discord
from discord import ui

from .channels import image_files
from .database import Database
from .offer_service import OfferService
from .posting import PostingService
from .presets import coupon_file

# Discord accepts changes to a private message for 15 minutes after a click.
PANEL_TIMEOUT_SECONDS = 14 * 60
MAX_OPTIONS = 25

_log = logging.getLogger(__name__)
Callback = Callable[[discord.Interaction], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class Services:
    database: Database
    offers: OfferService
    posting: PostingService
    # The category file behind "Set up coupon channel".
    coupons: dict[str, Any] = field(default_factory=coupon_file)


async def report_error(interaction: discord.Interaction, error: Exception) -> None:
    """Tell the user what is wrong. Only errors written for users are shown as they are."""
    if isinstance(error, ValueError):
        text = f"⚠️ {error}"
    else:
        _log.error("A menu action failed.", exc_info=error)
        text = "⚠️ Something went wrong. Please open `/awin` again."
    if interaction.response.is_done():
        await interaction.followup.send(text, ephemeral=True)
    else:
        await interaction.response.send_message(text, ephemeral=True)


def may_manage(interaction: discord.Interaction) -> bool:
    return interaction.guild_id is not None and interaction.permissions.manage_guild


class Panel(ui.View):
    def __init__(self, services: Services) -> None:
        super().__init__(timeout=PANEL_TIMEOUT_SECONDS)
        self.services = services
        self.content = ""
        self.embeds: list[discord.Embed] = []
        self.files: list[discord.File] = []

    async def load(self, interaction: discord.Interaction) -> None:
        """Set the content and add the controls."""
        raise NotImplementedError

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        # The permission may have been removed while the menu was open.
        if may_manage(interaction):
            return True
        await report_error(interaction, ValueError("You need the Manage Server permission."))
        return False

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: Any) -> None:
        await report_error(interaction, error)

    def button(
        self,
        label: str,
        callback: Callback,
        *,
        style: discord.ButtonStyle = discord.ButtonStyle.secondary,
        row: int | None = None,
        disabled: bool = False,
    ) -> None:
        item: ui.Button = ui.Button(label=label, style=style, row=row, disabled=disabled)
        item.callback = callback
        self.add_item(item)

    def show_offer(self, rendered: dict[str, Any]) -> None:
        """Show an offer as it will look in the channel."""
        self.embeds = [discord.Embed.from_dict(rendered["embed"])]
        self.files = image_files(rendered)
        self.add_item(ui.Button(**rendered["button"], row=0))

    def select(
        self,
        placeholder: str,
        options: Sequence[discord.SelectOption],
        callback: Callable[[discord.Interaction, list[str]], Awaitable[None]],
        *,
        row: int | None = None,
        min_values: int = 1,
        max_values: int = 1,
    ) -> None:
        item: ui.Select = ui.Select(
            placeholder=placeholder,
            options=list(options),
            row=row,
            min_values=min_values,
            max_values=max_values,
        )

        async def run(interaction: discord.Interaction) -> None:
            await callback(interaction, item.values)

        item.callback = run
        self.add_item(item)

    def goto(self, create: Callable[[], Panel]) -> Callback:
        async def run(interaction: discord.Interaction) -> None:
            await show(interaction, create())

        return run


async def show(interaction: discord.Interaction, panel: Panel) -> None:
    """Replace the current menu message with this panel."""
    if not interaction.response.is_done():
        # Awin can take longer than the three seconds Discord waits for an answer.
        await interaction.response.defer()
    await panel.load(interaction)
    await interaction.edit_original_response(
        content=panel.content[:2000], embeds=panel.embeds, attachments=panel.files, view=panel
    )


async def open_panel(interaction: discord.Interaction, panel: Panel) -> None:
    """Answer a slash command with a private menu."""
    if not may_manage(interaction):
        await report_error(interaction, ValueError("You need the Manage Server permission."))
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        await show(interaction, panel)
    except Exception as error:
        await report_error(interaction, error)


def clean(text: str, limit: int) -> str:
    """Prepare partner text for a list line."""
    text = " ".join(text.split())
    short = text if len(text) <= limit else text[: limit - 1].rstrip() + "…"
    return discord.utils.escape_markdown(short)


class FormModal(ui.Modal):
    """A form. Errors appear as a private message and the menu stays usable."""

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        await report_error(interaction, error)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if may_manage(interaction):
            return True
        await report_error(interaction, ValueError("You need the Manage Server permission."))
        return False
