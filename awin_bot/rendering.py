from __future__ import annotations

import re
from typing import Any

from .offers import Offer, OfferType

# German media authorities accept "Anzeige" or "Werbung" as a label, but not "ad" alone.
DISCLOSURE = "Anzeige · Ad"
COMMISSION_TEXT = "We earn a commission if you buy through our link. You pay nothing extra."

_MAX_TITLE = 256
_MAX_DESCRIPTION = 1500
_MAX_TERMS = 1000
_MAX_HEADLINE = 80
_MAX_BUTTON = 80
DEFAULT_COLOR = 0x7C5CFF
BANNER_NAME = "offer.png"

# An amount such as 10%, £4 or 10 €.
_BENEFIT = re.compile(r"\d\s*(?:%|€|£|\$)|(?:€|£|\$)\s*\d")


_WHOLE_SHOP = re.compile(r"\b(?:site|store)-?wide\b", re.IGNORECASE)
_ALL_ORDERS = re.compile(r"\ball orders\s*(?:[.,;!]|$)", re.IGNORECASE | re.MULTILINE)
_EXCEPTION = re.compile(
    r"\b(?:exclud\w+|exclusions?|except\w*|not valid|not applicable|selected)\b", re.IGNORECASE
)


def _shorten(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


def _applies_to(offer: Offer) -> str:
    """Say what a voucher covers. Awin has no field for it, only the shop's own texts."""
    texts = "\n".join(filter(None, (offer.title, offer.description, offer.terms)))
    if not _EXCEPTION.search(texts):
        if _WHOLE_SHOP.search(texts):
            return "The whole shop"
        if _ALL_ORDERS.search(texts):
            return "All orders"
    shop = _shorten(offer.advertiser_name or "this shop", _MAX_TITLE)
    return f"Purchases at {shop}. The shop's terms decide which products count."


def headline(offer: Offer) -> str:
    """Return the shop's own words that name the benefit. Some titles do not, only the text."""
    text = " ".join((offer.description or "").split())
    if len(text) <= _MAX_HEADLINE and _BENEFIT.search(text) and not _BENEFIT.search(offer.title):
        return text
    return " ".join(offer.title.split())


def render_offer(offer: Offer, *, color: int = DEFAULT_COLOR) -> dict[str, Any]:
    """Build the Discord message. Every fact in it comes from Awin."""
    shop = " ".join((offer.advertiser_name or "").split())
    benefit = headline(offer)
    heading = [f"# {_shorten(shop, _MAX_TITLE)}"] if shop else []
    heading.append(f"## {_shorten(benefit, _MAX_TITLE)}")
    seen = {benefit.casefold()}
    for text in (offer.title, offer.description):
        if text and " ".join(text.split()).casefold() not in seen:
            heading.append(_shorten(text, _MAX_DESCRIPTION))

    fields: list[dict[str, Any]] = []
    if offer.voucher_code:
        code = offer.voucher_code
        fields.append(
            {"name": "🎟️ Code", "value": code if "`" in code else f"`{code}`", "inline": True}
        )
    if offer.ends_at is not None:
        # Discord shows this in each reader's own time zone.
        fields.append(
            {
                "name": "⏳ Valid until",
                "value": f"<t:{offer.ends_at}:f>\n<t:{offer.ends_at}:R>",
                "inline": True,
            }
        )
    if not offer.all_regions and offer.region_codes:
        fields.append(
            {
                "name": "🌍 Available in",
                "value": _shorten(", ".join(offer.region_codes), 200),
                "inline": True,
            }
        )
    if offer.type is OfferType.VOUCHER:
        fields.append({"name": "🛒 Applies to", "value": _applies_to(offer), "inline": False})
    if offer.terms and " ".join(offer.terms.split()).casefold() not in seen:
        fields.append(
            {"name": "📄 Terms", "value": _shorten(offer.terms, _MAX_TERMS), "inline": False}
        )
    return {
        "content": f"**{DISCLOSURE}** · {COMMISSION_TEXT}",
        "embed": {"description": "\n".join(heading), "color": color, "fields": fields},
        "button": {
            "label": _shorten(f"Shop at {shop}", _MAX_BUTTON) if shop else "View offer",
            "emoji": "🛒",
            "url": offer.tracking_url,
        },
    }
