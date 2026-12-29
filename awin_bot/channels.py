from __future__ import annotations

import io
import re
from collections.abc import Mapping
from typing import Any

import discord
from discord import ui

from .posting import ChannelUnavailableError
from .rendering import BANNER_NAME

_REQUIRED = {
    "view_channel": "View Channel",
    "send_messages": "Send Messages",
    "embed_links": "Embed Links",
}


def missing_permissions(channel: discord.TextChannel) -> list[str]:
    permissions = channel.permissions_for(channel.guild.me)
    return [label for name, label in _REQUIRED.items() if not getattr(permissions, name)]


def require_post_channel(guild: discord.Guild | None, channel_id: int) -> discord.TextChannel:
    """Return a text or announcement channel in which the bot may post."""
    channel = guild.get_channel(channel_id) if guild else None
    if not isinstance(channel, discord.TextChannel):
        raise ChannelUnavailableError("Choose a normal text or announcement channel.")
    missing = missing_permissions(channel)
    if missing:
        raise ChannelUnavailableError(
            f"The bot cannot post in {channel.mention} yet. Missing: **{', '.join(missing)}**.\n"
            "Open **Edit Channel → Permissions**, add the bot and allow these permissions."
        )
    return channel


async def find_or_create_channel(guild: discord.Guild, name: str) -> int | None:
    """Return a text channel with this name. None if the bot may not create it.

    Decorated names count too, such as 🎟・random-coupons for random-coupons.
    """
    names = {channel.id: channel.name for channel in guild.text_channels}
    for channel_id, existing in names.items():
        if existing == name:
            return channel_id
    for channel_id, existing in names.items():
        if re.sub(r"[^\w-]|_", "", existing.casefold()).strip("-") == name:
            return channel_id
    if not guild.me.guild_permissions.manage_channels:
        return None
    try:
        return (await guild.create_text_channel(name)).id
    except discord.Forbidden:
        return None


def image_files(rendered: Mapping[str, Any]) -> list[discord.File]:
    image = rendered.get("image")
    return [discord.File(io.BytesIO(image), BANNER_NAME)] if image else []


class DiscordSender:
    def __init__(self, client: discord.Client, guild_id: int) -> None:
        self._client = client
        self._guild_id = guild_id

    async def check(self, channel_id: int) -> None:
        require_post_channel(self._client.get_guild(self._guild_id), channel_id)

    async def send(self, channel_id: int, rendered: Mapping[str, Any], *, nonce: str) -> int:
        channel = require_post_channel(self._client.get_guild(self._guild_id), channel_id)
        if rendered.get("image") and not channel.permissions_for(channel.guild.me).attach_files:
            # The picture is an extra. The offer itself is worth posting without it.
            embed = {key: value for key, value in rendered["embed"].items() if key != "image"}
            rendered = {**rendered, "embed": embed, "image": None}
        view = ui.View(timeout=None)
        view.add_item(ui.Button(**rendered["button"]))
        try:
            # With a nonce Discord drops repeats when the library retries after a server error.
            message = await channel.send(
                rendered["content"],
                embed=discord.Embed.from_dict(rendered["embed"]),
                files=image_files(rendered),
                view=view,
                nonce=nonce,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except (discord.Forbidden, discord.NotFound) as exc:
            raise ChannelUnavailableError("Discord refused the post.") from exc
        return message.id
