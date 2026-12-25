from awin_bot.categories import parse_settings
from awin_bot.offers import Offer, OfferType
from awin_bot.selection import (
    DAY_SECONDS,
    SAME_CONTENT_SECONDS,
    PostRecord,
    choose_offer,
    content_hash,
)

NOW = 1_800_000_000


def offer(offer_id="1", *, advertiser="10", ends_at=NOW + DAY_SECONDS, **changes):
    values = {
        "id": offer_id,
        "advertiser_id": advertiser,
        "advertiser_name": "Pixel Shop",
        "type": OfferType.PROMOTION,
        "title": f"Offer {offer_id}",
        "tracking_url": "https://www.awin1.com/cread.php?awinmid=10",
        "ends_at": ends_at,
        "all_regions": True,
    }
    return Offer(**{**values, **changes})


def category(**changes):
    return parse_settings(
        {"id": "gaming", "name": "Gaming", "partners": [{"advertiserId": "10"}], **changes}
    )


def post(item, *, at=NOW - 60, category_id="gaming"):
    return PostRecord(category_id, item.id, item.advertiser_id, content_hash(item), at)


def test_choice_respects_the_category_settings():
    offers = [
        offer("other-partner", advertiser="99"),
        offer("expired", ends_at=NOW - 1),
        offer("ends-in-minutes", ends_at=NOW + 600),
        offer("us", all_regions=False, region_codes=("US",)),
        offer("voucher", type=OfferType.VOUCHER, all_regions=False, region_codes=("DE",)),
    ]

    def chosen(**changes):
        result = choose_offer(category(**changes), offers, [], now=NOW)
        return result.offer.id if result.offer else result.reason

    assert chosen(regionCodes=["US"]) == "us"
    assert chosen(vouchersOnly=True) == "voucher"
    assert chosen(vouchersOnly=True, regionCodes=["US"]) == "no-offers"
    assert chosen(groups=["german"]) == "no-partners"


def test_partners_take_turns_and_urgent_offers_come_first():
    both = category(partners=[{"advertiserId": "10"}, {"advertiserId": "11"}], maxPostsPerDay=10)
    offers = [
        offer("a-later", ends_at=NOW + 3 * DAY_SECONDS),
        offer("a-soon", ends_at=NOW + DAY_SECONDS),
        offer("a-open", ends_at=None),
        offer("b", advertiser="11", ends_at=NOW + 9 * DAY_SECONDS),
    ]
    posts = []
    for step in range(4):
        now = NOW + step * 60
        posts.append(post(choose_offer(both, offers, posts, now=now).offer, at=now))

    assert [item.offer_id for item in posts] == ["a-soon", "b", "a-later", "a-open"]


def test_same_content_under_a_new_id_is_a_duplicate_for_90_days():
    posts = [post(offer("1", title="10% off"), at=NOW)]
    again = offer("2", title="10% OFF", ends_at=None)

    assert choose_offer(category(), [again], posts, now=NOW + 60).reason == "all-posted"
    assert choose_offer(category(), [again], posts, now=NOW + SAME_CONTENT_SECONDS).offer == again


def test_daily_limit_counts_only_own_posts_of_the_last_24_hours():
    limited = category(maxPostsPerDay=1)
    fresh = [offer("2", ends_at=None)]
    other = [post(offer("1"), at=NOW, category_id="deals")]
    own = [post(offer("1"), at=NOW)]

    assert choose_offer(limited, fresh, other, now=NOW + 60).offer == fresh[0]
    choice = choose_offer(limited, fresh, own, now=NOW + DAY_SECONDS - 1)
    assert (choice.reason, choice.available) == ("daily-limit", 1)
    assert choose_offer(limited, fresh, own, now=NOW + DAY_SECONDS).offer == fresh[0]
