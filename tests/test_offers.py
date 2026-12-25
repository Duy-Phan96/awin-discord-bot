import asyncio
import json

import pytest

from awin_bot import awin_api
from awin_bot.awin_api import AwinApiError, AwinClient
from awin_bot.http import HttpResponse
from awin_bot.offers import MAX_TEXT_LENGTH, Offer, OfferType, parse_offer

TOKEN = "fake-token-for-tests"


def row(promotion_id=1, **changes):
    value = {
        "promotionId": promotion_id,
        "type": "voucher",
        "advertiser": {"id": 10, "name": "Pixel Shop", "joined": True},
        "title": "10% off controllers",
        "description": "All controllers",
        "terms": "Once per customer",
        "startDate": "2026-12-01T00:00:00",
        "endDate": "2026-12-31T23:59:59",
        "urlTracking": "https://www.awin1.com/cread.php?awinmid=10&awinaffid=20",
        "regions": {"all": False, "list": [{"name": "Germany", "countryCode": "de"}]},
        "voucher": {"code": "PIXEL10", "exclusive": True, "attributable": False},
    }
    value.update(changes)
    return value


class Http:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    async def request(self, **kwargs):
        self.calls.append(kwargs)
        return self.responses.pop(0)


def response(payload, status=200):
    return HttpResponse(status, json.dumps(payload))


def load(http, **kwargs):
    sleeps = []

    async def sleep(seconds):
        sleeps.append(seconds)

    async def run():
        client = AwinClient(http, sleep=sleep)
        return await client.offers(token=TOKEN, publisher_id="20", **kwargs)

    return asyncio.run(run()), sleeps


def test_offer_is_normalized_and_survives_storage():
    offer = parse_offer(row())

    assert offer == Offer(
        id="1",
        advertiser_id="10",
        advertiser_name="Pixel Shop",
        type=OfferType.VOUCHER,
        title="10% off controllers",
        description="All controllers",
        terms="Once per customer",
        voucher_code="PIXEL10",
        exclusive=True,
        starts_at=1796083200,
        ends_at=1798761599,
        region_codes=("DE",),
        tracking_url="https://www.awin1.com/cread.php?awinmid=10&awinaffid=20",
    )
    assert Offer.from_dict(json.loads(json.dumps(offer.to_dict()))) == offer


def test_expired_and_upcoming_offers_are_not_live():
    offer = parse_offer(row())

    assert not offer.is_live(offer.starts_at - 1)
    assert offer.is_live(offer.starts_at)
    assert offer.is_live(offer.ends_at - 1)
    assert not offer.is_live(offer.ends_at)


def test_dates_with_an_offset_and_missing_dates_are_supported():
    offer = parse_offer(row(startDate="2026-12-01T01:00:00+01:00", endDate=None))

    assert offer.starts_at == 1796083200
    assert offer.ends_at is None
    assert offer.is_live(offer.starts_at)


def test_regions_match_worldwide_or_listed_countries_only():
    german = parse_offer(row())
    worldwide = parse_offer(row(regions={"all": True}))
    unknown = parse_offer(row(regions=None))

    assert german.available_in(("DE", "GB"))
    assert not german.available_in(("GB",))
    assert worldwide.available_in(("GB",))
    assert not unknown.available_in(("DE",))


def test_html_in_partner_text_becomes_plain_text():
    offer = parse_offer(row(title="Toys &amp; Games <b>Sale</b>", description="Under <10 EUR"))

    assert offer.title == "Toys & Games Sale"
    assert offer.description == "Under <10 EUR"


def test_long_text_is_shortened_and_promotions_never_get_a_code():
    offer = parse_offer(row(type="promotion", terms="x" * (MAX_TEXT_LENGTH + 1)))

    assert len(offer.terms) == MAX_TEXT_LENGTH
    assert offer.terms.endswith("…")
    assert offer.voucher_code is None


@pytest.mark.parametrize(
    "changes",
    [
        {"promotionId": None},
        {"title": " "},
        {"type": "competition"},
        {"advertiser": None},
        {"advertiser": {"id": 10, "joined": False}},
        {"endDate": "soon"},
        {"urlTracking": None},
        {"urlTracking": "http://www.awin1.com/cread.php"},
        {"urlTracking": "https://user:pass@www.awin1.com/cread.php"},
        {"urlTracking": "https://www.awin1.com/" + "x" * 512},
        {"voucher": {"code": "X" * 101}},
    ],
)
def test_unusable_offers_are_rejected(changes):
    with pytest.raises(ValueError):
        parse_offer(row(**changes))


def test_stored_offer_with_invalid_values_is_rejected():
    stored = parse_offer(row()).to_dict()

    for changes in ({"endsAt": "never"}, {"exclusive": "false"}, {"title": None}):
        with pytest.raises(ValueError, match="Stored Awin offer is invalid"):
            Offer.from_dict({**stored, **changes})


def test_client_loads_all_pages_with_header_only_authentication(monkeypatch):
    monkeypatch.setattr(awin_api, "OFFER_PAGE_SIZE", 2)
    http = Http(
        response({"data": [row(1), row(2)]}),
        response({"data": [row(3, title=None)]}),
    )

    result, sleeps = load(http, offer_type=OfferType.VOUCHER, region_codes=("DE",))

    assert [offer.id for offer in result.offers] == ["1", "2"]
    assert result.skipped == 1
    assert sleeps == []
    assert [call["json_body"]["pagination"]["page"] for call in http.calls] == [1, 2]
    for call in http.calls:
        assert call["method"] == "POST"
        assert call["url"] == "https://api.awin.com/publisher/20/promotions"
        assert call["headers"]["Authorization"] == f"Bearer {TOKEN}"
        assert "query" not in call
        assert TOKEN not in json.dumps(call["json_body"])
        assert call["json_body"]["filters"] == {
            "membership": "joined",
            "status": "active",
            "type": "voucher",
            "regionCodes": ["DE"],
        }


def test_client_requests_all_types_and_regions_by_default():
    http = Http(response([]))

    result, _ = load(http)

    assert result.offers == ()
    assert http.calls[0]["json_body"]["filters"] == {
        "membership": "joined",
        "status": "active",
        "type": "all",
    }


def test_only_long_listings_wait_between_pages(monkeypatch):
    monkeypatch.setattr(awin_api, "OFFER_PAGE_SIZE", 1)
    pages = [response([row(number)]) for number in range(12)]

    result, sleeps = load(Http(*pages, response([])))

    assert len(result.offers) == 12
    assert sleeps == [awin_api.SECONDS_BETWEEN_OFFER_PAGES] * 3


def test_incomplete_listings_fail(monkeypatch):
    monkeypatch.setattr(awin_api, "OFFER_PAGE_SIZE", 1)
    with pytest.raises(AwinApiError, match="incomplete"):
        load(Http(response([row(1)]), response([row(1)])))
    with pytest.raises(AwinApiError, match="rate limit"):
        load(Http(response([row(1)]), response({}, status=429)))

    monkeypatch.setattr(awin_api, "MAX_OFFER_PAGES", 1)
    with pytest.raises(AwinApiError, match="incomplete"):
        load(Http(response([row(1)])))


@pytest.mark.parametrize(
    "answer",
    [
        response({}, status=401),
        response({}),
        response({"data": ["broken"]}),
        HttpResponse(200, "not json"),
    ],
)
def test_client_errors_never_contain_the_token(answer):
    with pytest.raises(AwinApiError) as error:
        load(Http(answer))

    assert TOKEN not in str(error.value)
