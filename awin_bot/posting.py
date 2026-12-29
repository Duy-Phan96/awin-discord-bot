from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, Protocol

from .banner import BannerMaker
from .categories import Category, parse_file, parse_settings
from .database import Database
from .offer_service import is_stale
from .offers import Offer
from .rendering import BANNER_NAME, render_offer
from .selection import Choice, choose_offer

# If nothing could be posted, the category looks again after this time at the latest.
RETRY_SECONDS = 60 * 60

_log = logging.getLogger(__name__)


class ChannelUnavailableError(ValueError):
    """The bot cannot post in the channel, and nothing was sent."""


class Sender(Protocol):
    async def check(self, channel_id: int) -> None:
        """Raise ChannelUnavailableError if the bot cannot post there."""

    async def send(self, channel_id: int, rendered: Mapping[str, Any], *, nonce: str) -> int:
        """Send a post and return the message id.

        ChannelUnavailableError means that Discord refused it. After any other error the post
        may have arrived.
        """


@dataclass(frozen=True, slots=True)
class Preview:
    category: Category
    choice: Choice
    # Identifies the settings that were previewed. None if the category cannot start yet.
    token: str | None


@dataclass(frozen=True, slots=True)
class RunResult:
    """``result`` is "sent" or the reason why nothing was posted for certain."""

    result: str
    offer: Offer | None = None


class PostingService:
    """Categories and their posts.

    The database calls are synchronous. Code without an ``await`` in between, such as choosing
    and reserving an offer, therefore cannot be interrupted by another run.
    """

    def __init__(
        self, database: Database, sender: Sender, banners: BannerMaker | None = None
    ) -> None:
        self._db = database
        self._sender = sender
        self._banners = banners

    async def render(self, offer: Offer) -> dict[str, Any]:
        """Build the message with its picture. Without a picture the post still works."""
        banner = await self._banners.create(offer) if self._banners else None
        if banner is None:
            return render_offer(offer)
        rendered = render_offer(offer, color=banner.color)
        rendered["embed"]["image"] = {"url": f"attachment://{BANNER_NAME}"}
        rendered["image"] = banner.png
        return rendered

    def get(self, guild_id: int, category_id: str) -> Category:
        category = self._db.category(guild_id, category_id)
        if category is None:
            raise ValueError("This category no longer exists.")
        return category

    def create(self, guild_id: int, category_id: str, name: str) -> Category:
        if self._db.category(guild_id, category_id):
            raise ValueError("A category with this name already exists.")
        category = parse_settings({"id": category_id, "name": name})
        self._save(guild_id, category)
        return category

    def update(self, guild_id: int, category_id: str, changes: Mapping[str, Any]) -> Category:
        current = self.get(guild_id, category_id)
        category = parse_settings({**changes, "id": category_id}, base=current)
        self._save(guild_id, category, current)
        return category

    async def set_channel(self, guild_id: int, category_id: str, channel_id: int) -> Category:
        await self._sender.check(channel_id)
        current = self.get(guild_id, category_id)
        category = replace(current, channel_id=channel_id)
        self._save(guild_id, category, current)
        return category

    def import_file(self, guild_id: int, value: Any) -> Category:
        """Import a category file. It has no channel and always waits for a new preview."""
        imported = parse_file(value)
        current = self._db.category(guild_id, imported.id)
        category = replace(imported, channel_id=current.channel_id if current else None)
        self._save(guild_id, category, current)
        return category

    def delete(self, guild_id: int, category_id: str) -> None:
        self._db.delete_category(guild_id, category_id)

    def preview(self, guild_id: int, category_id: str) -> Preview:
        category = self.get(guild_id, category_id)
        choice = self._choose(guild_id, category, int(time.time()))
        can_start = category.channel_id is not None and bool(category.advertiser_ids)
        return Preview(category, choice, _token(category) if can_start else None)

    async def start(self, guild_id: int, category_id: str, token: str) -> Category:
        """Start automatic posting with the settings that were previewed."""
        category = self.get(guild_id, category_id)
        if category.channel_id is None:
            raise ValueError("Choose a channel first.")
        await self._sender.check(category.channel_id)
        current = self.get(guild_id, category_id)
        if token != _token(current):
            raise ValueError("The settings have changed. Please open a new preview.")
        category = replace(current, enabled=True)
        self._save(guild_id, category, current)
        return category

    def pause(self, guild_id: int, category_id: str) -> None:
        current = self.get(guild_id, category_id)
        self._save(guild_id, replace(current, enabled=False), current)

    def _save(self, guild_id: int, category: Category, current: Category | None = None) -> None:
        next_run_at = None
        if category.enabled:
            unchanged = (
                current is not None
                and current.enabled
                and current.interval_seconds == category.interval_seconds
            )
            if unchanged:
                next_run_at = self._db.category_run(guild_id, category.id).next_run_at
            else:
                # The first post comes at once, but never closer to the previous one than allowed.
                last = self._db.history(guild_id, category.id, limit=1)
                earliest = last[0].posted_at + category.interval_seconds if last else 0
                next_run_at = max(int(time.time()), earliest)
        self._db.save_category(guild_id, category, next_run_at=next_run_at)

    def _choose(self, guild_id: int, category: Category, now: int) -> Choice:
        if is_stale(self._db.account(guild_id), now=now):
            return Choice(None, "offers-stale", 0)
        return choose_offer(
            category, self._db.offers(guild_id), self._db.posts(guild_id, category), now=now
        )

    async def run_due(self, guild_id: int, *, now: int) -> None:
        for category_id in self._db.due_categories(guild_id, now=now):
            category = self.get(guild_id, category_id)
            # Set before the run, so an error can never cause a quick series of posts.
            self._db.schedule_category(guild_id, category_id, now + category.interval_seconds)
            try:
                outcome = await self.run(guild_id, category_id, scheduled=True)
            except Exception:
                _log.exception("Category %s failed.", category_id)
                continue
            if outcome.result not in {"sent", "unconfirmed"}:
                wait = min(category.interval_seconds, RETRY_SECONDS)
                self._db.schedule_category(guild_id, category_id, now + wait)

    async def run(
        self,
        guild_id: int,
        category_id: str,
        *,
        scheduled: bool = False,
        expected_offer_id: str | None = None,
    ) -> RunResult:
        """Post the next offer. ``expected_offer_id`` is the one a user saw in the preview."""
        checked = self.get(guild_id, category_id)
        if checked.channel_id is None:
            raise ValueError("Choose a channel first.")
        try:
            # Checked first, so a missing permission is found before an offer is reserved.
            await self._sender.check(checked.channel_id)
        except ChannelUnavailableError:
            return self._finish(guild_id, category_id, "channel-unavailable")

        category = self._db.category(guild_id, category_id)
        if (
            category is None
            or category.channel_id != checked.channel_id
            or (scheduled and not category.enabled)
        ):
            return RunResult("changed")
        now = int(time.time())
        choice = self._choose(guild_id, category, now)
        offer = choice.offer
        if offer is None:
            return self._finish(guild_id, category_id, choice.reason)
        if expected_offer_id is not None and offer.id != expected_offer_id:
            return RunResult("changed")
        post_id = self._db.reserve_post(guild_id, category, offer, now=now)

        try:
            message_id = await self._sender.send(
                category.channel_id, await self.render(offer), nonce=f"awin-{post_id}"
            )
        except ChannelUnavailableError:
            self._db.release_post(post_id)
            return self._finish(guild_id, category_id, "channel-unavailable")
        except Exception:
            # The post may have arrived. It stays on record to avoid a double post.
            _log.exception("Discord did not confirm a post of category %s.", category_id)
            return self._finish(guild_id, category_id, "unconfirmed", offer)
        self._db.confirm_post(post_id, message_id)
        return self._finish(guild_id, category_id, "sent", offer)

    def _finish(
        self, guild_id: int, category_id: str, result: str, offer: Offer | None = None
    ) -> RunResult:
        self._db.record_run(guild_id, category_id, result, now=int(time.time()))
        return RunResult(result, offer)


def _token(category: Category) -> str:
    """Change with every setting that affects posts."""
    value = json.dumps([category.settings(), category.channel_id], sort_keys=True)
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
