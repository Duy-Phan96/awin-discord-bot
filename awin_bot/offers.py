from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from html import unescape
from typing import Any
from urllib.parse import urlparse

MAX_TITLE_LENGTH = 300
MAX_TEXT_LENGTH = 2000
MAX_VOUCHER_CODE_LENGTH = 100
# Discord rejects longer link-button URLs.
MAX_URL_LENGTH = 512
_HTML_TAG = re.compile(r"</?[a-zA-Z][^<>]*>")


class OfferType(StrEnum):
    PROMOTION = "promotion"
    VOUCHER = "voucher"


@dataclass(frozen=True, slots=True)
class Offer:
    """One Awin promotion or voucher, reduced to what Awin itself supplied."""

    id: str
    advertiser_id: str
    advertiser_name: str | None
    type: OfferType
    title: str
    tracking_url: str
    description: str | None = None
    terms: str | None = None
    voucher_code: str | None = None
    exclusive: bool = False
    starts_at: int | None = None
    ends_at: int | None = None
    all_regions: bool = False
    region_codes: tuple[str, ...] = ()

    def is_live(self, now: int) -> bool:
        """Return whether the offer may be shown at this Unix time."""
        started = self.starts_at is None or self.starts_at <= now
        return started and (self.ends_at is None or now < self.ends_at)

    def available_in(self, region_codes: tuple[str, ...]) -> bool:
        return self.all_regions or not set(self.region_codes).isdisjoint(region_codes)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "advertiserId": self.advertiser_id,
            "advertiserName": self.advertiser_name,
            "type": self.type.value,
            "title": self.title,
            "description": self.description,
            "terms": self.terms,
            "voucherCode": self.voucher_code,
            "exclusive": self.exclusive,
            "startsAt": self.starts_at,
            "endsAt": self.ends_at,
            "allRegions": self.all_regions,
            "regionCodes": list(self.region_codes),
            "trackingUrl": self.tracking_url,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> Offer:
        try:
            exclusive = value.get("exclusive", False)
            all_regions = value.get("allRegions", False)
            regions = value.get("regionCodes", ())
            if not isinstance(exclusive, bool) or not isinstance(all_regions, bool):
                raise TypeError
            if not isinstance(regions, (list, tuple)):
                raise TypeError
            return cls(
                id=_required(value["id"]),
                advertiser_id=_required(value["advertiserId"]),
                advertiser_name=_text(value.get("advertiserName")),
                type=OfferType(str(value["type"])),
                title=_required(value["title"]),
                description=_text(value.get("description")),
                terms=_text(value.get("terms")),
                voucher_code=_text(value.get("voucherCode")),
                exclusive=exclusive,
                starts_at=_optional_timestamp(value.get("startsAt")),
                ends_at=_optional_timestamp(value.get("endsAt")),
                all_regions=all_regions,
                region_codes=tuple(str(item) for item in regions),
                tracking_url=_https_url(value["trackingUrl"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Stored Awin offer is invalid.") from exc


def parse_offer(row: Mapping[str, Any]) -> Offer:
    """Normalize one row of the Awin Offers API.

    Raises ValueError when a value needed for a correct post is missing or unusable.
    """
    advertiser = row.get("advertiser")
    if not isinstance(advertiser, Mapping):
        raise ValueError("Offer has no advertiser.")
    if advertiser.get("joined") is False:
        raise ValueError("Offer belongs to an advertiser that is not joined.")
    offer_type = OfferType(_required(row.get("type")).lower())

    voucher = row.get("voucher")
    voucher = voucher if isinstance(voucher, Mapping) else {}
    code = _text(voucher.get("code")) if offer_type is OfferType.VOUCHER else None
    if code and len(code) > MAX_VOUCHER_CODE_LENGTH:
        # A shortened code would not work.
        raise ValueError("Offer voucher code is too long.")

    regions = row.get("regions")
    regions = regions if isinstance(regions, Mapping) else {}
    listed = regions.get("list")
    codes = {
        code_value.upper()
        for item in (listed if isinstance(listed, list) else [])
        if isinstance(item, Mapping) and (code_value := _text(item.get("countryCode")))
    }

    return Offer(
        id=_required(row.get("promotionId")),
        advertiser_id=_required(advertiser.get("id")),
        advertiser_name=_text(advertiser.get("name")),
        type=offer_type,
        title=_shorten(_required(_plain(row.get("title"))), MAX_TITLE_LENGTH),
        description=_shorten(_plain(row.get("description")), MAX_TEXT_LENGTH),
        terms=_shorten(_plain(row.get("terms")), MAX_TEXT_LENGTH),
        voucher_code=code,
        exclusive=voucher.get("exclusive") is True,
        starts_at=_awin_time(row.get("startDate")),
        ends_at=_awin_time(row.get("endDate")),
        all_regions=regions.get("all") is True,
        region_codes=tuple(sorted(codes)),
        tracking_url=_https_url(row.get("urlTracking")),
    )


def _text(value: Any) -> str | None:
    if value is None:
        return None
    return str(value).strip() or None


def _plain(value: Any) -> str | None:
    """Advertisers sometimes enter HTML, which Discord would show literally."""
    text = _text(value)
    if text is None:
        return None
    return _text(re.sub(r"[ \t]{2,}", " ", unescape(_HTML_TAG.sub(" ", text))))


def _required(value: Any) -> str:
    text = _text(value)
    if text is None:
        raise ValueError("Offer is missing a required value.")
    return text


def _shorten(value: str | None, limit: int) -> str | None:
    if value is None or len(value) <= limit:
        return value
    return value[: limit - 1].rstrip() + "…"


def _optional_timestamp(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("Offer time must be a Unix timestamp.")
    return value


def _awin_time(value: Any) -> int | None:
    """Convert an Awin date. Awin documents UTC, usually without an offset."""
    text = _text(value)
    if text is None:
        return None
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return int(parsed.timestamp())


def _https_url(value: Any) -> str:
    url = _required(value)
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("Offer tracking URL must use https.")
    if len(url) > MAX_URL_LENGTH:
        raise ValueError("Offer tracking URL is too long.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Offer tracking URL must not contain credentials.")
    return url
