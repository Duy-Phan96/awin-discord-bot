from __future__ import annotations

from typing import Any

from .offers import Offer

# German media authorities accept "Anzeige" or "Werbung" as a label, but not "ad" alone.
DISCLOSURE = "Anzeige · Ad"
COMMISSION_TEXT = "We earn a commission if you buy through our link. You pay nothing extra."

_MAX_TITLE = 256
_MAX_DESCRIPTION = 1500
_MAX_TERMS = 1000


def _shorten(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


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
