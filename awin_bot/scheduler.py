from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable

from .awin_api import AwinApiError
from .backup import DailyBackup
from .database import Database
from .offer_service import SYNC_INTERVAL_SECONDS, OfferService
from .posting import PostingService

TICK_SECONDS = 30
SYNC_RETRY_SECONDS = 30 * 60

_log = logging.getLogger(__name__)


class Scheduler:
    """Refreshes the offers and runs the categories. All due times are in the database."""

    def __init__(
        self,
        database: Database,
        offers: OfferService,
        posting: PostingService,
        guild_id: int,
        *,
        backup: DailyBackup | None = None,
        alive: Callable[[], None] = lambda: None,
    ) -> None:
        self._db = database
        self._offers = offers
        self._posting = posting
        self._guild_id = guild_id
        self._backup = backup
        self._alive = alive
        self._last_attempt = 0

    async def run(self) -> None:
        while True:
            now = int(time.time())
            try:
                self._back_up(now)
            except Exception:
                # The bot keeps posting and tries again with the next tick.
                _log.exception("The database backup failed.")
            try:
                await self.tick(now)
            except Exception:
                _log.exception("Scheduled work failed.")
            self._alive()
            await asyncio.sleep(TICK_SECONDS)

    def _back_up(self, now: int) -> None:
        if self._backup and self._backup.run(now):
            _log.info("Database backup written.")

    async def tick(self, now: int) -> None:
        await self._refresh(now)
        await self._posting.run_due(self._guild_id, now=now)

    async def _refresh(self, now: int) -> None:
        account = self._db.account(self._guild_id)
        if account is None:
            return
        due = account.synced_at is None or now - account.synced_at >= SYNC_INTERVAL_SECONDS
        if not due or now - self._last_attempt < SYNC_RETRY_SECONDS:
            return
        self._last_attempt = now
        try:
            result = await self._offers.sync(self._guild_id)
        except AwinApiError as exc:
            _log.warning("Offer refresh failed: %s", exc)
        else:
            _log.info("Offers refreshed: %d found, %d new.", result.found, result.new)
