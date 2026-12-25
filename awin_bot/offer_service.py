from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass

from .awin_api import AwinAccount, AwinApiError, AwinClient, AwinProgramme
from .categories import with_new_partners
from .database import Account, Database
from .offers import Offer, OfferType

SYNC_INTERVAL_SECONDS = 6 * 60 * 60
# Four missed refreshes. Older data may contain offers that Awin withdrew.
MAX_AGE_SECONDS = 24 * 60 * 60

_log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SyncResult:
    found: int
    new: int
    removed: int
    skipped: int


class OfferService:
    """The Awin account of a Discord server and its offers."""

    def __init__(self, database: Database, client: AwinClient, token: str) -> None:
        self._db = database
        self._client = client
        self._token = token
        self._locks: dict[int, asyncio.Lock] = {}

    async def accounts(self) -> list[AwinAccount]:
        accounts = await self._call(self._client.accounts(token=self._token))
        if not accounts:
            raise AwinApiError("No Awin publisher account is available for this token.")
        return accounts

    async def partners(self, guild_id: int) -> list[AwinProgramme]:
        """Return the joined partners sorted by name."""
        programmes = await self._call(
            self._client.programmes(
                token=self._token,
                publisher_id=self._account(guild_id).publisher_id,
                relationship="joined",
            )
        )
        return sorted(programmes, key=lambda item: (item.name.casefold(), item.id))

    async def add_new_partners(self, guild_id: int) -> None:
        """Add new joined partners to the categories that take them by themselves."""
        if not any(category.auto_partners for category in self._db.categories(guild_id)):
            return
        joined = [(item.id, item.name, item.country_code) for item in await self.partners(guild_id)]
        # Read again, because the categories may have changed during the request.
        for category in self._db.categories(guild_id):
            if not category.auto_partners:
                continue
            changed = with_new_partners(category, joined)
            if changed != category:
                run = self._db.category_run(guild_id, category.id)
                self._db.save_category(guild_id, changed, next_run_at=run.next_run_at)

    async def sync(self, guild_id: int) -> SyncResult:
        """Replace the stored offers with the current listing of Awin."""
        async with self._locks.setdefault(guild_id, asyncio.Lock()):
            publisher_id = self._account(guild_id).publisher_id
            try:
                result = await self._call(
                    self._client.offers(token=self._token, publisher_id=publisher_id)
                )
            except AwinApiError as exc:
                if self._account(guild_id).publisher_id == publisher_id:
                    self._db.record_sync_error(guild_id, str(exc))
                raise
            if self._account(guild_id).publisher_id != publisher_id:
                raise AwinApiError("The Awin account changed during the refresh. Please try again.")
            known = {offer.id for offer in self._db.offers(guild_id)}
            current = {offer.id for offer in result.offers}
            self._db.replace_offers(guild_id, result.offers, now=int(time.time()))
        try:
            await self.add_new_partners(guild_id)
        except AwinApiError:
            # The offers are fresh. The next refresh looks for new partners again.
            _log.warning("New partners could not be loaded.")
        return SyncResult(
            found=len(current),
            new=len(current - known),
            removed=len(known - current),
            skipped=result.skipped,
        )

    def _account(self, guild_id: int) -> Account:
        account = self._db.account(guild_id)
        if account is None:
            raise AwinApiError("Connect an Awin account first.")
        return account

    @staticmethod
    async def _call(request):
        try:
            return await request
        except AwinApiError:
            raise
        except Exception as exc:
            # Library errors can contain request details, so only a safe text is passed on.
            raise AwinApiError("Awin could not be reached.") from exc


def is_stale(account: Account | None, *, now: int) -> bool:
    return account is None or account.synced_at is None or now - account.synced_at > MAX_AGE_SECONDS


def live_offers(offers: Iterable[Offer], *, now: int, vouchers_only: bool = False) -> list[Offer]:
    """Return the offers that are valid now, those ending first at the top."""
    return sorted(
        (
            offer
            for offer in offers
            if offer.is_live(now) and (not vouchers_only or offer.type is OfferType.VOUCHER)
        ),
        key=lambda offer: (offer.ends_at is None, offer.ends_at or 0, offer.id),
    )
