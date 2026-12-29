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


def render_offer(offer: Offer) -> dict[str, Any]:
    """Build the Discord message. Every fact in it comes from Awin."""
    fields: list[dict[str, Any]] = []
    if offer.voucher_code:
        code = offer.voucher_code
        fields.append(
            {"name": "Code", "value": code if "`" in code else f"`{code}`", "inline": True}
        )
    if offer.ends_at is not None:
        # Discord shows this in each reader's own time zone.
        fields.append({"name": "Valid until", "value": f"<t:{offer.ends_at}:f>", "inline": True})
    if not offer.all_regions and offer.region_codes:
        fields.append(
            {
                "name": "Available in",
                "value": _shorten(", ".join(offer.region_codes), 200),
                "inline": True,
            }
        )
    if offer.type is OfferType.VOUCHER:
        fields.append({"name": "Applies to", "value": _applies_to(offer), "inline": False})
    if offer.terms:
        fields.append(
            {"name": "Terms", "value": _shorten(offer.terms, _MAX_TERMS), "inline": False}
        )

    embed: dict[str, Any] = {"title": _shorten(offer.title, _MAX_TITLE), "fields": fields}
    if offer.advertiser_name:
        embed["author"] = {"name": _shorten(offer.advertiser_name, _MAX_TITLE)}
    if offer.description and offer.description != offer.title:
        embed["description"] = _shorten(offer.description, _MAX_DESCRIPTION)
    return {
        "content": f"**{DISCLOSURE}** · {COMMISSION_TEXT}",
        "embed": embed,
        "button": {"label": "View offer", "url": offer.tracking_url},
    }
