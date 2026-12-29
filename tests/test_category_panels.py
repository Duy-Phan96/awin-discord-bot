import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import discord
import pytest
from discord_fakes import GUILD, Attachment, Guild, User
from test_panels import Awin, live, setup
from test_posting import Sender

from awin_bot.channels import DiscordSender
from awin_bot.home import HomePanel
from awin_bot.posting import ChannelUnavailableError
from awin_bot.presets import coupon_file
from awin_bot.scheduler import Scheduler


def partner(number, name, country):
    return {"id": number, "name": name, "primaryRegion": {"countryCode": country}}


async def ready(*, names=("general", "deals", "secret"), channel_id=2):
    """A connected bot with one international and one German partner."""
    awin = Awin(live(1), live(2), live(3, advertiser={"id": 11, "name": "Spielhaus"}))
    awin.partners = [partner(10, "Pixel Shop", "GB"), partner(11, "Spielhaus", "DE")]
    sender = Sender()
    services = setup(awin, sender)
    user = User(services, guild=Guild(names, locked={"secret"}), channel_id=channel_id)
    await user.open(HomePanel(services))
    await user.press("Connect Awin")
    await user.press("Categories")
    return user, sender


async def create(user):
    await user.press("New category")
    await user.submit(name="Gaming & Co")


def test_from_a_new_category_to_automatic_posts():
    async def run():
        user, sender = await ready()
        await create(user)
        assert "Next step: choose the partners." in user.text
        assert user.item("Preview").disabled

        await user.press("Partners")
        await user.choose("Choose partners", "10", "11")
        await user.press("Done")
        assert "1 in use, 1 switched off by the shop rule" in user.text
        await user.press("Channel")
        await user.press("Use this channel")
        assert "<#2>" in user.text
        await user.press("Rules")
        await user.choose("Which shops", "both")
        await user.press("Edit")
        await user.submit(name="Games", hours="0,5", limit="5", regions="gb us")
        assert "every 30 minutes" in user.text
        assert "GB, US" in user.text
        await user.press("Edit")
        await user.submit(name="Games", hours="4", limit="5", regions="")
        await user.press("Back")
        assert "2 in use" in user.text

        await user.press("Preview")
        assert "Ad · Affiliate link" in user.text
        previewed = user.panel.embeds[0].title
        assert sender.sent == []
        await user.press("Start")
        assert "▶️ Active" in user.text
        services = user.services
        scheduler = Scheduler(services.database, services.offers, services.posting, GUILD)
        await scheduler.tick(10**10)
        assert sender.sent == [(2, previewed)]

        await user.press("History")
        assert f"https://discord.com/channels/{GUILD}/2/1001" in user.text
        await user.press("Back")
        await user.press("Pause")
        assert "⏸️ Paused" in user.text
        await scheduler.tick(2 * 10**10)
        assert len(sender.sent) == 1
        assert user.notices == []

    asyncio.run(run())


def coupon(number, advertiser):
    return live(
        number, type="voucher", voucher={"code": f"C{number}"}, advertiser={"id": advertiser}
    )


async def coupons_ready(*names, error=None, may_create=False):
    """Two usable partners, one from Germany and one that is excluded."""
    awin = Awin(
        live(1, type="promotion"),
        coupon(2, 10),
        coupon(3, 11),
        coupon(4, 14),
        coupon(5, 15),
    )
    awin.partners = [
        partner(10, "Pixel Shop", "GB"),
        partner(11, "Spielhaus", "DE"),
        partner(14, "Vape Shop", "DE"),
        partner(15, "Chair Shop", "DE"),
    ]
    sender = Sender()
    sender.check_error = error
    coupons = coupon_file(excluded=["14"], english=["15", "16"])
    services = replace(setup(awin, sender), coupons=coupons)
    guild = Guild(names, may_create=may_create)
    user = User(services, guild=guild, channel_id=1)
    await user.open(HomePanel(services))
    await user.press("Connect Awin")
    await user.press("Categories")
    await user.press("Set up coupon channel")
    return user, awin, sender


def test_the_coupon_channel_is_set_up_with_two_clicks():
    async def run():
        user, awin, sender = await coupons_ready("general", may_create=True)
        assert user.guild.channels[2].name == "random-coupons"
        assert "next post in <#2>. Offers waiting: 2." in user.text
        assert sender.sent == []
        await user.press("Start")
        assert "3 in use, 1 switched off by the shop rule" in user.text
        assert "vouchers only" in user.text

        # A partner that joins later takes part, also while the category is active.
        services = user.services
        before = services.database.category_run(GUILD, "random-coupons").next_run_at
        awin.partners.append(partner(12, "Late Shop", "US"))
        await services.offers.sync(GUILD)
        category = services.posting.get(GUILD, "random-coupons")
        assert category.enabled
        assert "Chair Shop" in {item.name for item in category.partners}
        assert category.advertiser_ids == {"10", "15", "16", "12"}
        assert services.database.category_run(GUILD, "random-coupons").next_run_at == before
        await user.press("Back")
        assert not user.shows("Set up coupon channel")
        assert user.notices == []

    asyncio.run(run())


def test_the_coupon_setup_uses_an_existing_channel_or_explains_what_is_missing():
    async def run():
        user, _, _ = await coupons_ready("general", "random-coupons")
        assert "next post in <#2>" in user.text
        assert len(user.guild.channels) == 2

        # An emoji and a separator around the name do not lead to a second channel.
        for name in ("🎟・random-coupons", "🎟️│random-coupons", "random-coupons-🎁"):
            user, _, _ = await coupons_ready("not-random-coupons", name, may_create=True)
            assert "next post in <#2>" in user.text
            assert len(user.guild.channels) == 2

        user, _, _ = await coupons_ready("general")
        assert "may not create channels" in user.text
        await user.press("Use this channel")
        assert "<#1>" in user.text

        user, _, _ = await coupons_ready(
            "random-coupons", error=ChannelUnavailableError("Missing: Send Messages.")
        )
        assert "⚠️ Missing: Send Messages." in user.text

    asyncio.run(run())


def test_removed_partners_stay_out_of_the_automatic_intake():
    async def run():
        user, awin, _ = await coupons_ready("random-coupons")
        services = user.services
        await user.press("Back")
        await user.press("Partners")
        assert "added automatically" in user.text
        await user.choose("Choose partners", "15")
        await services.offers.sync(GUILD)
        category = services.posting.get(GUILD, "random-coupons")
        # The chosen shop keeps its group, although Awin lists it under Germany.
        assert category.advertiser_ids == {"15"}
        assert {"10", "11", "14"} <= category.excluded_ids

        await user.press("Do not add new partners")
        awin.partners.append(partner(12, "Late Shop", "US"))
        await services.offers.sync(GUILD)
        assert services.posting.get(GUILD, "random-coupons").advertiser_ids == {"15"}

        # Only partners that join after switching it on count as new.
        await user.press("Done")
        await user.press("Partners")
        await user.press("Add new partners automatically")
        awin.partners.append(partner(13, "Later Shop", "US"))
        await services.offers.sync(GUILD)
        assert services.posting.get(GUILD, "random-coupons").advertiser_ids == {"15", "13"}

    asyncio.run(run())


def test_a_single_post_needs_no_start():
    async def run():
        user, sender = await ready()
        await create(user)
        await user.press("Partners")
        await user.choose("Choose partners", "10")
        await user.press("Done")
        await user.press("Channel")
        await user.choose("Choose a channel", "1")
        await user.press("Preview")
        await user.press("Post this once now")
        assert "✅ Posted." in user.text
        assert "⏸️ Paused" in user.text
        assert len(sender.sent) == 1

    asyncio.run(run())


def test_a_stale_preview_posts_and_starts_nothing():
    async def run():
        user, sender = await ready()
        await create(user)
        posting = user.services.posting
        posting.update(GUILD, "gaming-co", {"partners": [{"advertiserId": "10"}]})
        await posting.set_channel(GUILD, "gaming-co", 2)
        await user.press("Channel")
        await user.press("Back")
        await user.press("Preview")
        await posting.run(GUILD, "gaming-co")
        await user.press("Post this once now")
        assert "next offer has changed" in user.text
        assert len(sender.sent) == 1

        posting.update(GUILD, "gaming-co", {"maxPostsPerDay": 9})
        await user.press("Start")
        assert "settings have changed" in user.notices[-1]
        assert not posting.get(GUILD, "gaming-co").enabled

    asyncio.run(run())


def test_channels_are_paged_searched_and_explained():
    async def run():
        names = [f"channel-{number}" for number in range(1, 60)] + ["secret"]
        user, _ = await ready(names=names, channel_id=30)
        await create(user)
        await user.press("Channel")
        assert "Page 2 of 3" in user.text
        await user.press("Search")
        await user.submit(name="#Sec")
        assert "1 found" in user.text
        assert user.item("Choose a channel").options[0].label == "🔒 secret"
        await user.choose("Choose a channel", "60")
        assert "Missing: **Send Messages, Embed Links**" in user.notices[-1]
        assert user.services.posting.get(GUILD, "gaming-co").channel_id is None

        # The menu was opened in a thread or voice channel.
        user.channel_id = 999
        await user.press("Use this channel")
        assert "normal text or announcement channel" in user.notices[-1]

    asyncio.run(run())


def test_partners_that_left_can_be_removed():
    async def run():
        user, _ = await ready()
        await create(user)
        user.services.posting.update(
            GUILD, "gaming-co", {"partners": [{"advertiserId": "77", "name": "Gone"}]}
        )
        await user.press("Partners")
        options = {option.value: option for option in user.item("Choose partners").options}
        assert options["77"].default
        assert "no longer joined" in options["77"].description
        await user.choose("Choose partners", "77", "10")
        assert len(user.services.posting.get(GUILD, "gaming-co").partners) == 2
        await user.choose("Choose partners")
        assert user.services.posting.get(GUILD, "gaming-co").partners == ()

    asyncio.run(run())


def test_export_import_and_delete():
    async def run():
        user, _ = await ready()
        await create(user)
        await user.press("Export file")
        exported = user.files[-1]
        assert exported.filename == "gaming-co.json"
        data = exported.fp.read()
        await user.press("Delete")
        await user.press("Delete for good")
        assert "Gaming &" not in user.text

        await user.press("Import file")
        await user.submit(file=Attachment(b"{broken"))
        assert "valid JSON" in user.notices[-1]
        await user.submit(file=Attachment(json.dumps({"format": "x"}).encode()))
        assert "not an Awin category file" in user.notices[-1]
        await user.submit(file=Attachment(data))
        assert "Imported and paused" in user.text

    asyncio.run(run())


@pytest.mark.parametrize(
    "changes",
    [{"hours": "0"}, {"hours": "169"}, {"hours": "soon"}, {"limit": "0"}, {"regions": "Germany"}],
)
def test_wrong_rules_are_explained_and_change_nothing(changes):
    async def run():
        user, _ = await ready()
        await create(user)
        before = user.services.posting.get(GUILD, "gaming-co")
        await user.press("Rules")
        await user.press("Edit")
        await user.submit(**{"name": "X", "hours": "4", "limit": "3", "regions": "", **changes})
        assert user.notices[-1].startswith("⚠️")
        assert user.services.posting.get(GUILD, "gaming-co") == before

    asyncio.run(run())


def test_pause_all():
    async def run():
        user, _ = await ready()
        await create(user)
        posting = user.services.posting
        posting.update(GUILD, "gaming-co", {"partners": [{"advertiserId": "10"}]})
        await posting.set_channel(GUILD, "gaming-co", 2)
        await posting.start(GUILD, "gaming-co", posting.preview(GUILD, "gaming-co").token)
        await user.press("Back")
        await user.press("Pause all")
        assert not posting.get(GUILD, "gaming-co").enabled
        assert not user.shows("Pause all")

    asyncio.run(run())


def test_sender_posts_with_a_nonce_and_reports_refusals():
    async def run():
        guild = Guild(["deals", "secret"], locked={"secret"})
        sender = DiscordSender(SimpleNamespace(get_guild=lambda _: guild), GUILD)
        calls = []
        failure = None

        async def send(content, **kwargs):
            calls.append((content, kwargs))
            if failure:
                raise failure
            return SimpleNamespace(id=42)

        type(guild.channels[1]).send = lambda self, content, **kwargs: send(content, **kwargs)
        rendered = {
            "content": "Ad · Affiliate link",
            "embed": {"title": "Offer"},
            "button": {"label": "View offer", "url": "https://www.awin1.com/x"},
        }
        try:
            assert await sender.send(1, rendered, nonce="awin-1") == 42
            _, options = calls[0]
            assert options["nonce"] == "awin-1"
            assert options["allowed_mentions"].everyone is False
            assert options["view"].children[0].url == "https://www.awin1.com/x"

            with pytest.raises(ChannelUnavailableError):
                await sender.send(2, rendered, nonce="awin-2")
            assert len(calls) == 1
            response = SimpleNamespace(status=403, reason="Forbidden")
            failure = discord.Forbidden(response, "Missing Access")
            with pytest.raises(ChannelUnavailableError):
                await sender.send(1, rendered, nonce="awin-3")
        finally:
            del type(guild.channels[1]).send

    asyncio.run(run())


def test_a_channel_without_permissions_is_named_and_works_after_the_fix():
    async def run():
        guild = Guild(["general", "🎟・random-coupons"], locked={"🎟・random-coupons"})
        client = SimpleNamespace(get_guild=lambda _: guild)
        awin = Awin(coupon(2, 10))
        awin.partners = [partner(10, "Pixel Shop", "GB")]
        user = User(setup(awin, DiscordSender(client, GUILD)), guild=guild, channel_id=1)
        await user.open(HomePanel(user.services))
        await user.press("Connect Awin")
        await user.press("Categories")
        await user.press("Set up coupon channel")
        assert "cannot post in <#2> yet" in user.text
        assert "Missing: **Send Messages, Embed Links**" in user.text
        assert len(guild.channels) == 2

        guild.channels[2].locked = False
        await user.choose("Choose a channel", "2")
        await user.press("Preview")
        assert "next post in <#2>" in user.text

    asyncio.run(run())
