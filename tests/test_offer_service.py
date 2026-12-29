import asyncio
import json
import sqlite3

import pytest
from test_offers import TOKEN, row

from awin_bot.awin_api import AwinApiError, AwinClient
from awin_bot.database import Database
from awin_bot.http import HttpResponse
from awin_bot.offer_service import MAX_AGE_SECONDS, OfferService, is_stale, live_offers
from awin_bot.offers import parse_offer
from awin_bot.rendering import DEFAULT_COLOR, render_offer

GUILD = 1


class Http:
    """Answers with the first rows, status or error that a test sets."""

    def __init__(self, rows=()):
        self.rows = list(rows)
        self.status = 200
        self.error = None
        self.during_request = lambda: None

    async def request(self, **kwargs):
        self.during_request()
        if self.error:
            raise self.error
        return HttpResponse(self.status, json.dumps(self.rows))


def service(http, path=":memory:"):
    database = Database(str(path))
    database.select_account(GUILD, "20", "My Community")
    return OfferService(database, AwinClient(http), TOKEN), database


def test_refresh_replaces_the_stored_offers():
    http = Http([row(1), row(2)])
    offers, database = service(http)
    asyncio.run(offers.sync(GUILD))
    http.rows = [row(2), row(3), row(4, title=None)]
    result = asyncio.run(offers.sync(GUILD))

    assert (result.found, result.new, result.removed, result.skipped) == (2, 1, 1, 1)
    assert [offer.id for offer in database.offers(GUILD)] == ["2", "3"]


def test_offers_survive_a_restart(tmp_path):
    path = tmp_path / "data" / "bot.sqlite"
    offers, database = service(Http([row(1)]), path)
    asyncio.run(offers.sync(GUILD))
    stored = database.offers(GUILD)
    database.close()

    reopened = Database(str(path))
    assert reopened.offers(GUILD) == stored
    assert reopened.account(GUILD).publisher_id == "20"
    assert reopened.offers(2) == []


def test_failed_refresh_keeps_the_offers_and_hides_details():
    http = Http([row(1)])
    offers, database = service(http)
    asyncio.run(offers.sync(GUILD))
    http.error = RuntimeError(f"request with {TOKEN} failed")

    with pytest.raises(AwinApiError) as error:
        asyncio.run(offers.sync(GUILD))

    assert TOKEN not in str(error.value)
    assert database.account(GUILD).last_error == "Awin could not be reached."
    assert len(database.offers(GUILD)) == 1
    http.error = None
    asyncio.run(offers.sync(GUILD))
    assert database.account(GUILD).last_error is None


def test_another_publisher_never_gets_the_old_tracking_links():
    http = Http([row(1)])
    offers, database = service(http)
    asyncio.run(offers.sync(GUILD))
    database.select_account(GUILD, "20", "New name")
    assert len(database.offers(GUILD)) == 1
    database.select_account(GUILD, "21", "Other")
    assert database.offers(GUILD) == []

    http.during_request = lambda: database.select_account(GUILD, "22", "Third")
    with pytest.raises(AwinApiError, match="changed"):
        asyncio.run(offers.sync(GUILD))
    assert database.offers(GUILD) == []


def test_an_account_is_required():
    offers = OfferService(Database(":memory:"), AwinClient(Http()), TOKEN)

    with pytest.raises(AwinApiError, match="Connect"):
        asyncio.run(offers.sync(GUILD))
    with pytest.raises(AwinApiError, match="No Awin publisher"):
        asyncio.run(offers.accounts())


def test_offers_become_stale_after_a_day():
    offers, database = service(Http([row(1)]))
    assert is_stale(database.account(GUILD), now=0)
    asyncio.run(offers.sync(GUILD))
    synced_at = database.account(GUILD).synced_at

    assert not is_stale(database.account(GUILD), now=synced_at + MAX_AGE_SECONDS)
    assert is_stale(database.account(GUILD), now=synced_at + MAX_AGE_SECONDS + 1)


def test_live_offers_are_sorted_and_filtered():
    offers, database = service(
        Http(
            [
                row(1, endDate=None, type="promotion"),
                row(2, endDate="2027-01-05T00:00:00"),
                row(3, endDate="2027-01-02T00:00:00"),
                row(4, endDate="2026-12-02T00:00:00"),
            ]
        )
    )
    asyncio.run(offers.sync(GUILD))
    now = 1798000000

    assert [item.id for item in live_offers(database.offers(GUILD), now=now)] == ["3", "2", "1"]
    vouchers = live_offers(database.offers(GUILD), now=now, vouchers_only=True)
    assert [item.id for item in vouchers] == ["3", "2"]


def test_post_shows_the_disclosure_and_only_awin_values():
    offers, database = service(Http([row(1)]))
    asyncio.run(offers.sync(GUILD))
    post = render_offer(database.offers(GUILD)[0])

    assert post["content"] == (
        "**Anzeige · Ad** · We earn a commission if you buy through our link."
        " You pay nothing extra."
    )
    assert post["embed"] == {
        "description": "# Pixel Shop\n## 10% off controllers\nAll controllers",
        "color": DEFAULT_COLOR,
        "fields": [
            {"name": "🎟️ Code", "value": "`PIXEL10`", "inline": True},
            {
                "name": "⏳ Valid until",
                "value": "<t:1798761599:f>\n<t:1798761599:R>",
                "inline": True,
            },
            {"name": "🌍 Available in", "value": "DE", "inline": True},
            {
                "name": "🛒 Applies to",
                "value": "Purchases at Pixel Shop. The shop's terms decide which products count.",
                "inline": False,
            },
            {"name": "📄 Terms", "value": "Once per customer", "inline": False},
        ],
    }
    assert post["button"]["url"].startswith("https://www.awin1.com/")


NEUTRAL = "Purchases at Pixel Shop. The shop's terms decide which products count."


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"title": "5% OFF sitewide"}, "The whole shop"),
        ({"title": "Sale", "terms": "10% off storewide"}, "The whole shop"),
        ({"title": "10% off all orders"}, "All orders"),
        ({"title": "10% off all orders over $50"}, NEUTRAL),
        ({"title": "£4 off £20", "description": "£4 off £20"}, NEUTRAL),
        ({"title": "10% off sitewide", "terms": "Sale items excluded"}, NEUTRAL),
        ({"title": "Save 10%", "terms": "10% off all eSIMs. Not valid on top-ups."}, NEUTRAL),
    ],
)
def test_voucher_says_what_it_applies_to_without_guessing(changes, expected):
    fields = render_offer(parse_offer(row(1, **changes)))["embed"]["fields"]
    assert {"name": "🛒 Applies to", "value": expected, "inline": False} in fields


def test_promotion_has_no_applies_to_line():
    fields = render_offer(parse_offer(row(1, type="promotion")))["embed"]["fields"]
    assert "🛒 Applies to" not in [field["name"] for field in fields]


def test_database_of_a_newer_version_is_refused(tmp_path):
    path = tmp_path / "bot.sqlite"
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA user_version = 999")
    connection.close()

    with pytest.raises(RuntimeError, match="newer"):
        Database(str(path))


def test_post_leads_with_the_benefit_even_if_the_title_hides_it():
    offer = parse_offer(row(1, title="Daily", description="10% off storewide", terms=None))
    assert render_offer(offer)["embed"]["description"] == (
        "# Pixel Shop\n## 10% off storewide\nDaily"
    )
