import asyncio
import time

import pytest
from test_offers import row

from awin_bot import posting as posting_module
from awin_bot.categories import MAX_CATEGORIES, export_file
from awin_bot.database import Database
from awin_bot.offers import parse_offer
from awin_bot.posting import RETRY_SECONDS, ChannelUnavailableError, PostingService

GUILD = 1
HOUR = 3600


class Sender:
    def __init__(self):
        self.sent = []
        self.nonces = []
        self.error = None
        self.check_error = None

    async def check(self, channel_id):
        await asyncio.sleep(0)
        if self.check_error:
            raise self.check_error

    async def send(self, channel_id, rendered, *, nonce):
        await asyncio.sleep(0)
        if self.error:
            raise self.error
        self.sent.append(
            (channel_id, rendered["embed"]["description"].split("\n")[1].removeprefix("## "))
        )
        self.nonces.append(nonce)
        return 1000 + len(self.sent)


class World:
    """A database with offers and a clock that tests can move."""

    def __init__(self, monkeypatch, path=":memory:", offers=3):
        self.now = int(time.time())
        monkeypatch.setattr(posting_module.time, "time", lambda: self.now)
        self.path = str(path)
        self.sender = Sender()
        self.restart()
        self.db.select_account(GUILD, "20", "My Community")
        self.refresh(offers)

    def restart(self):
        self.db = Database(self.path)
        self.posting = PostingService(self.db, self.sender)

    def refresh(self, count):
        offers = [
            parse_offer(
                row(
                    number,
                    title=f"Offer {number}",
                    startDate="2020-01-01T00:00:00",
                    endDate="2099-01-01T00:00:00",
                )
            )
            for number in range(1, count + 1)
        ]
        self.db.replace_offers(GUILD, offers, now=self.now)

    async def create(self, category_id="gaming", *, channel_id=5, **changes):
        self.posting.create(GUILD, category_id, category_id)
        self.posting.update(GUILD, category_id, {"partners": [{"advertiserId": "10"}], **changes})
        await self.posting.set_channel(GUILD, category_id, channel_id)

    async def start(self, category_id="gaming"):
        token = self.posting.preview(GUILD, category_id).token
        await self.posting.start(GUILD, category_id, token)

    async def tick(self, seconds=0):
        self.now += seconds
        await self.posting.run_due(GUILD, now=self.now)

    async def run(self, category_id="gaming", **kwargs):
        return (await self.posting.run(GUILD, category_id, **kwargs)).result

    @property
    def titles(self):
        return [title for _, title in self.sender.sent]


@pytest.fixture
def world(monkeypatch):
    return World(monkeypatch)


def test_a_category_starts_only_with_the_previewed_settings(world):
    async def run():
        world.posting.create(GUILD, "gaming", "Gaming")
        assert world.posting.preview(GUILD, "gaming").token is None
        world.posting.update(GUILD, "gaming", {"partners": [{"advertiserId": "10"}]})
        await world.posting.set_channel(GUILD, "gaming", 5)
        token = world.posting.preview(GUILD, "gaming").token
        world.posting.update(GUILD, "gaming", {"vouchersOnly": True})
        with pytest.raises(ValueError, match="changed"):
            await world.posting.start(GUILD, "gaming", token)
        await world.tick(HOUR)
        assert world.titles == []

        await world.start()
        await world.tick()
        assert world.titles == ["Offer 1"]

    asyncio.run(run())


def test_posts_follow_the_interval_and_never_repeat_after_a_restart(monkeypatch, tmp_path):
    async def run():
        world = World(monkeypatch, tmp_path / "bot.sqlite", offers=2)
        await world.create(intervalSeconds=HOUR)
        await world.start()
        await world.tick()
        await world.tick(HOUR - 1)
        assert world.titles == ["Offer 1"]
        world.db.close()
        world.restart()
        await world.tick()
        assert world.titles == ["Offer 1"]
        await world.tick(1)
        assert world.titles == ["Offer 1", "Offer 2"]
        await world.tick(HOUR)
        assert len(world.titles) == 2
        assert world.db.category_run(GUILD, "gaming").last_result == "all-posted"
        assert len(set(world.sender.nonces)) == 2

    asyncio.run(run())


def test_a_long_downtime_causes_one_post_and_no_series(world):
    async def run():
        await world.create(intervalSeconds=HOUR)
        await world.start()
        world.now += 10 * HOUR
        await world.tick()
        await world.tick(30)
        assert len(world.titles) == 1

    asyncio.run(run())


def test_new_offers_are_posted_soon_although_the_interval_is_long(world):
    async def run():
        world.refresh(0)
        await world.create(intervalSeconds=24 * HOUR)
        await world.start()
        await world.tick()
        world.refresh(1)
        await world.tick(RETRY_SECONDS)
        assert world.titles == ["Offer 1"]

    asyncio.run(run())


def test_pause_and_restart_keep_the_distance_between_posts(world):
    async def run():
        await world.create(intervalSeconds=HOUR)
        await world.start()
        await world.tick()
        world.posting.pause(GUILD, "gaming")
        await world.tick(60)
        await world.start()
        await world.tick(60)
        assert len(world.titles) == 1
        await world.tick(HOUR)
        assert len(world.titles) == 2

    asyncio.run(run())


def test_a_changed_interval_applies_from_the_latest_post(world):
    async def run():
        await world.create(intervalSeconds=24 * HOUR)
        await world.start()
        await world.tick()
        world.posting.update(GUILD, "gaming", {"name": "Games"})
        assert world.db.category_run(GUILD, "gaming").next_run_at == world.now + 24 * HOUR
        world.posting.update(GUILD, "gaming", {"intervalSeconds": HOUR})
        assert world.db.category_run(GUILD, "gaming").next_run_at == world.now + HOUR

    asyncio.run(run())


def test_a_crash_while_sending_skips_the_offer(world):
    async def run():
        world.refresh(1)
        await world.create()
        world.sender.error = asyncio.CancelledError()
        with pytest.raises(asyncio.CancelledError):
            await world.run()
        world.sender.error = None

        assert await world.run() == "all-posted"
        assert world.db.history(GUILD, "gaming", limit=1)[0].message_id is None

    asyncio.run(run())


def test_unconfirmed_posts_are_not_repeated_but_refused_ones_are(world):
    async def run():
        await world.create()
        world.sender.error = ChannelUnavailableError("no")
        assert await world.run() == "channel-unavailable"
        assert world.posting.preview(GUILD, "gaming").choice.available == 3
        world.sender.error = TimeoutError()
        assert await world.run() == "unconfirmed"
        assert world.posting.preview(GUILD, "gaming").choice.available == 2

    asyncio.run(run())


def test_a_missing_permission_uses_up_no_offer(world):
    async def run():
        await world.create()
        await world.start()
        world.sender.check_error = ChannelUnavailableError("no")
        await world.tick()
        assert world.db.category_run(GUILD, "gaming").last_result == "channel-unavailable"
        world.sender.check_error = None
        await world.tick(RETRY_SECONDS)
        assert world.titles == ["Offer 1"]

    asyncio.run(run())


def test_simultaneous_runs_post_different_offers(world):
    async def run():
        world.refresh(6)
        await world.create(maxPostsPerDay=3)
        await world.create("deals")
        await asyncio.gather(*(world.run() for _ in range(5)), world.run("deals"))

        # Both categories use one channel. Gaming stops at its daily limit.
        assert len(world.titles) == len(set(world.titles)) == 4

    asyncio.run(run())


def test_categories_in_different_channels_may_share_an_offer(world):
    async def run():
        world.refresh(1)
        await world.create()
        await world.create("deals", channel_id=6)
        await world.run()
        await world.run("deals")
        assert world.sender.sent == [(5, "Offer 1"), (6, "Offer 1")]

    asyncio.run(run())


def test_old_offers_are_never_posted(world):
    async def run():
        await world.create()
        await world.start()
        world.now += 25 * HOUR
        await world.tick()
        assert world.titles == []
        assert world.db.category_run(GUILD, "gaming").last_result == "offers-stale"

    asyncio.run(run())


def test_pausing_during_a_run_stops_the_post(world):
    async def run():
        await world.create()
        await world.start()
        task = asyncio.create_task(world.posting.run(GUILD, "gaming", scheduled=True))
        await asyncio.sleep(0)
        world.posting.pause(GUILD, "gaming")
        assert (await task).result == "changed"
        assert world.titles == []

    asyncio.run(run())


def test_only_the_previewed_offer_is_posted_by_hand(world):
    async def run():
        await world.create()
        assert await world.run(expected_offer_id="2") == "changed"
        assert await world.run(expected_offer_id="1") == "sent"
        assert world.titles == ["Offer 1"]

    asyncio.run(run())


def test_a_recreated_category_repeats_nothing(world):
    async def run():
        world.refresh(1)
        await world.create()
        await world.run()
        world.posting.delete(GUILD, "gaming")
        await world.create()
        assert await world.run() == "all-posted"

    asyncio.run(run())


def test_import_over_an_active_category_pauses_it_and_keeps_the_channel(world):
    async def run():
        await world.create()
        await world.start()
        file = export_file(world.posting.get(GUILD, "gaming"))
        category = world.posting.import_file(GUILD, {**file, "name": "Games"})
        assert (category.name, category.channel_id, category.enabled) == ("Games", 5, False)
        await world.tick(HOUR)
        assert world.titles == []

    asyncio.run(run())


def test_an_invalid_change_stores_nothing_and_the_number_is_limited(world):
    world.posting.create(GUILD, "gaming", "Gaming")
    before = world.posting.get(GUILD, "gaming")
    with pytest.raises(ValueError):
        world.posting.update(GUILD, "gaming", {"name": "New", "maxPostsPerDay": 99})
    assert world.posting.get(GUILD, "gaming") == before

    for number in range(MAX_CATEGORIES - 1):
        world.posting.create(GUILD, f"category-{number}", "Name")
    with pytest.raises(ValueError, match="At most"):
        world.posting.create(GUILD, "one-more", "Name")
