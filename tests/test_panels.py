import asyncio
import json
from types import SimpleNamespace

import discord
import pytest
from discord_fakes import GUILD, User, headline_of
from test_offers import TOKEN, row

from awin_bot.__main__ import main
from awin_bot.awin_api import AwinClient
from awin_bot.bot import AwinBot
from awin_bot.config import Config
from awin_bot.database import Database
from awin_bot.home import HomePanel
from awin_bot.http import HttpResponse
from awin_bot.offer_service import SYNC_INTERVAL_SECONDS, OfferService
from awin_bot.panels import Services
from awin_bot.posting import PostingService
from awin_bot.scheduler import SYNC_RETRY_SECONDS, Scheduler


class Awin:
    """Fake Awin API with accounts, partners and offers."""

    def __init__(self, *offers):
        self.offers = list(offers)
        self.accounts = [
            {"accountId": 20, "accountName": "My Community", "accountType": "publisher"}
        ]
        self.partners = []
        self.status = 200
        self.calls = 0

    async def request(self, *, url, **kwargs):
        self.calls += 1
        if url.endswith("/accounts"):
            payload = {"accounts": self.accounts}
        elif url.endswith("/programmes"):
            payload = self.partners
        else:
            payload = {"data": self.offers}
        return HttpResponse(self.status, json.dumps(payload))


def live(number, **changes):
    return row(
        number,
        **{
            "title": f"Offer {number}",
            "startDate": "2020-01-01T00:00:00",
            "endDate": "2099-01-01T00:00:00",
            **changes,
        },
    )


def setup(awin, sender=None):
    database = Database(":memory:")
    offers = OfferService(database, AwinClient(awin), TOKEN)
    return Services(database, offers, PostingService(database, sender))


def test_connect_browse_and_preview():
    async def run():
        awin = Awin(*(live(number) for number in range(1, 13)))
        services = setup(awin)
        user = User(services)
        await user.open(HomePanel(services))
        assert "not connected" in user.text

        await user.press("Connect Awin")
        assert "12 offers found" in user.text
        await user.press("Offers")
        assert "page 1 of 2" in user.text
        await user.press("▶")
        assert "page 2 of 2" in user.text

        await user.choose("Preview an offer", "9")
        assert "Anzeige · Ad" in user.text
        assert headline_of(user.panel) == "Offer 9"
        await user.press("Back")
        assert "page 2 of 2" in user.text
        await user.press("Vouchers only")
        assert user.text.startswith("## Vouchers")
        await user.press("Back")
        assert "**Account:** My Community" in user.text
        assert user.notices == []

    asyncio.run(run())


def test_the_account_is_chosen_if_there_are_several():
    async def run():
        awin = Awin(live(1))
        awin.accounts.append({"accountId": 21, "accountName": "Other", "accountType": "publisher"})
        services = setup(awin)
        user = User(services)
        await user.open(HomePanel(services))
        await user.press("Connect Awin")
        await user.choose("Choose an account", "21")

        assert services.database.account(GUILD).publisher_name == "Other"
        assert "1 offers found" in user.text

    asyncio.run(run())


def test_errors_are_shown_without_the_token():
    async def run():
        awin = Awin()
        awin.status = 401
        services = setup(awin)
        user = User(services)
        await user.open(HomePanel(services))
        await user.press("Connect Awin")

        assert "rejected the access token" in user.notices[0]
        assert TOKEN not in user.notices[0]

    asyncio.run(run())


def test_unexpected_errors_reveal_nothing():
    async def run():
        services = setup(Awin(live(1)))
        user = User(services)
        await user.open(HomePanel(services))
        services.database.close()
        await user.press("Connect Awin")

        assert user.notices == ["⚠️ Something went wrong. Please open `/awin` again."]

    asyncio.run(run())


def test_only_managers_can_use_the_menu():
    async def run():
        services = setup(Awin(live(1)))
        user = User(services)
        user.manager = False
        await user.open(HomePanel(services))
        assert user.panel is None

        user.manager = True
        await user.open(HomePanel(services))
        user.manager = False
        await user.press("Connect Awin")
        assert services.database.account(GUILD) is None
        assert len(user.notices) == 2

    asyncio.run(run())


def test_scheduler_refreshes_every_six_hours_and_waits_after_a_failure():
    async def run():
        awin = Awin(live(1))
        services = setup(awin)
        scheduler = Scheduler(services.database, services.offers, services.posting, GUILD)
        await scheduler.tick(10_000)
        assert awin.calls == 0

        services.database.select_account(GUILD, "20", "My Community")
        awin.status = 500
        await scheduler.tick(10_000)
        await scheduler.tick(10_030)
        assert awin.calls == 1
        awin.status = 200
        await scheduler.tick(10_000 + SYNC_RETRY_SECONDS)
        assert awin.calls == 2

        synced_at = services.database.account(GUILD).synced_at
        await scheduler.tick(synced_at + SYNC_INTERVAL_SECONDS - 1)
        assert awin.calls == 2
        await scheduler.tick(synced_at + SYNC_INTERVAL_SECONDS)
        assert awin.calls == 3

    asyncio.run(run())


ENV = {
    "DISCORD_TOKEN": "discord-secret",
    "AWIN_ACCESS_TOKEN": "awin-secret",
    "DISCORD_GUILD_ID": "123456789012345678",
}


def test_configuration_hides_the_tokens():
    config = Config.from_env(ENV)

    assert config.guild_id == 123456789012345678
    assert "secret" not in repr(config)


@pytest.mark.parametrize("name", ENV)
def test_missing_configuration_is_named(name):
    with pytest.raises(ValueError, match=name):
        Config.from_env({**ENV, name: " "})


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (discord.LoginFailure("no"), "rejected"),
        (discord.Forbidden(SimpleNamespace(status=403, reason="no"), "no"), "not on the"),
    ],
)
def test_start_problems_are_explained_without_a_traceback(monkeypatch, capsys, error, text):
    def run(*args, **kwargs):
        raise error

    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(AwinBot, "run", run)

    assert main() == 1
    output = capsys.readouterr().err
    assert text in output
    assert "secret" not in output


def test_partner_lists_of_the_environment_are_validated():
    env = {
        "DISCORD_TOKEN": "a",
        "AWIN_ACCESS_TOKEN": "b",
        "DISCORD_GUILD_ID": "123456789012345678",
        "AWIN_EXCLUDED_PARTNERS": "14, 17,14",
    }
    config = Config.from_env(env)
    assert config.excluded_partners == ("14", "17")
    assert config.english_partners == ()
    with pytest.raises(ValueError, match="AWIN_ENGLISH_PARTNERS"):
        Config.from_env({**env, "AWIN_ENGLISH_PARTNERS": "Shop"})
