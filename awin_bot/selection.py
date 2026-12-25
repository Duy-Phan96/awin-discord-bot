"""Which offer a category posts next."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from .categories import Category
from .offers import Offer, OfferType

DAY_SECONDS = 24 * 60 * 60
# Partners list the same offer again under a new id. After this time it counts as new.
SAME_CONTENT_SECONDS = 90 * DAY_SECONDS
# An offer that ends within the hour is not worth a post.
MIN_REMAINING_SECONDS = 60 * 60


def content_hash(offer: Offer) -> str:
    value = json.dumps([offer.advertiser_id, offer.title.casefold(), offer.voucher_code])
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True, slots=True)
class PostRecord:
    category_id: str
    offer_id: str
    advertiser_id: str
    content_hash: str
    posted_at: int


@dataclass(frozen=True, slots=True)
class Choice:
    offer: Offer | None
    reason: str | None
    available: int


def choose_offer(
    category: Category, offers: Iterable[Offer], posts: Sequence[PostRecord], *, now: int
) -> Choice:
    """Pick the next offer.

    ``posts`` are those of the category and of others in its channel. The partner whose last
    post is the longest ago comes first, then the offer that ends first.
    """
    if not category.advertiser_ids:
        return Choice(None, "no-partners", 0)
    matching = [
        offer
        for offer in offers
        if offer.advertiser_id in category.advertiser_ids
        and offer.is_live(now)
        and (offer.ends_at is None or offer.ends_at - now >= MIN_REMAINING_SECONDS)
        and (not category.vouchers_only or offer.type is OfferType.VOUCHER)
        and (not category.region_codes or offer.available_in(category.region_codes))
    ]
    if not matching:
        return Choice(None, "no-offers", 0)
    posted_ids = {post.offer_id for post in posts}
    recent_content = {
        post.content_hash for post in posts if now - post.posted_at < SAME_CONTENT_SECONDS
    }
    fresh = [
        offer
        for offer in matching
        if offer.id not in posted_ids and content_hash(offer) not in recent_content
    ]
    if not fresh:
        return Choice(None, "all-posted", 0)
    own = [post for post in posts if post.category_id == category.id]
    if sum(now - post.posted_at < DAY_SECONDS for post in own) >= category.max_posts_per_day:
        return Choice(None, "daily-limit", len(fresh))
    last_post = {post.advertiser_id: post.posted_at for post in own}
    return Choice(
        min(
            fresh,
            key=lambda offer: (
                last_post.get(offer.advertiser_id, 0),
                offer.ends_at is None,
                offer.ends_at or 0,
                offer.id,
            ),
        ),
        None,
        len(fresh),
    )
