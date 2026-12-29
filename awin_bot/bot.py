from __future__ import annotations

import asyncio
import logging
import tempfile
from pathlib import Path

import aiohttp
import discord
from discord import app_commands

from .awin_api import AwinClient
from .backup import DailyBackup
from .banner import BannerMaker
from .channels import DiscordSender
from .config import Config
from .database import Database
from .home import HomePanel
from .http import HttpClient
from .offer_service import OfferService
from .panels import Services, open_panel
from .posting import PostingService
from .presets import coupon_file
from .scheduler import Scheduler

# The container counts as healthy while this file is recent. See compose.yaml.
ALIVE_FILE = Path(tempfile.gettempdir()) / "awin-bot-alive"

_log = logging.getLogger(__name__)


class AwinBot(discord.Client):
    def __init__(self, config: Config) -> None:
        # Slash commands and channel names need no privileged intent.
        super().__init__(
            intents=discord.Intents(guilds=True),
            allowed_mentions=discord.AllowedMentions.none(),
        )
        self.config = config
        self.tree = app_commands.CommandTree(self)
        self._scheduler_task: asyncio.Task[None] | None = None
        self._connected = False

    async def setup_hook(self) -> None:
        self.http_session = aiohttp.ClientSession()
        self.database = Database(self.config.database_path, backup_folder=self.config.backup_folder)
        client = AwinClient(HttpClient(self.http_session))
        offers = OfferService(self.database, client, self.config.awin_token)
        posting = PostingService(
            self.database,
            DiscordSender(self, self.config.guild_id),
            BannerMaker(self.http_session),
        )
        coupons = coupon_file(
            excluded=self.config.excluded_partners, english=self.config.english_partners
        )
        self.services = Services(self.database, offers, posting, coupons)
        self.scheduler = Scheduler(
            self.database,
            offers,
            posting,
            self.config.guild_id,
            backup=(
                DailyBackup(self.config.database_path, self.config.backup_folder)
                if self.config.backup_folder
                else None
            ),
            alive=self._report_alive,
        )

        guild = discord.Object(self.config.guild_id)
        self.tree.add_command(self._awin_command(), guild=guild)
        await self.tree.sync(guild=guild)

    def _awin_command(self) -> app_commands.Command:
        @app_commands.command(name="awin", description="Manage Awin offers")
        @app_commands.default_permissions(manage_guild=True)
        async def awin(interaction: discord.Interaction) -> None:
            await open_panel(interaction, HomePanel(self.services))

        return awin

    def _report_alive(self) -> None:
        if self._connected:
            ALIVE_FILE.touch()

    async def on_disconnect(self) -> None:
        self._connected = False

    async def on_resumed(self) -> None:
        self._connected = True

    async def on_ready(self) -> None:
        self._connected = True
        if self.get_guild(self.config.guild_id) is None:
            _log.warning("The bot is not a member of the configured Discord server.")
        # Discord repeats this event after a reconnect.
        if self._scheduler_task is None:
            self._scheduler_task = asyncio.create_task(self.scheduler.run())
        _log.info("Bot is ready.")

    async def close(self) -> None:
        if self._scheduler_task:
            self._scheduler_task.cancel()
            await asyncio.gather(self._scheduler_task, return_exceptions=True)
        await super().close()
        if hasattr(self, "http_session"):
            await self.http_session.close()
        if hasattr(self, "database"):
            self.database.close()
