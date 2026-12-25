from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .offers import Offer, OfferType, parse_offer

AWIN_API_BASE = "https://api.awin.com"
OFFER_PAGE_SIZE = 100
MAX_OFFER_PAGES = 20
OFFER_TIMEOUT_SECONDS = 30.0
# Awin allows 20 calls per minute and user.
SECONDS_BETWEEN_OFFER_PAGES = 3.5
# The usual listing is short and must not wait.
OFFER_PAGES_WITHOUT_WAIT = 10


class AwinApiError(ValueError):
    """Safe, user-facing Awin API error without credential material."""


@dataclass(frozen=True, slots=True)
class AwinAccount:
    id: str
    name: str
    account_type: str
    user_role: str | None = None


@dataclass(frozen=True, slots=True)
class AwinProgramme:
    id: str
    name: str
    relationship: str | None
    status: str | None
    logo_url: str | None
    description: str | None
    country_code: str | None
    currency_code: str | None
    click_through_url: str | None


@dataclass(frozen=True, slots=True)
class AwinOfferResult:
    """Complete offer listing. ``skipped`` counts rows that could not be used."""

    offers: tuple[Offer, ...]
    skipped: int


def _text(value: Any) -> str | None:
    if value is None:
        return None
    result = str(value).strip()
    return result or None


def _objects(payload: Any, *, label: str) -> list[Mapping[str, Any]]:
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, Mapping):
        if isinstance(payload.get("accounts"), list):
            rows = payload["accounts"]
        elif isinstance(payload.get("programmes"), list):
            rows = payload["programmes"]
        elif isinstance(payload.get("programs"), list):
            rows = payload["programs"]
        elif "accountId" in payload or "id" in payload:
            rows = [payload]
        else:
            raise AwinApiError(f"Awin returned an unexpected {label} response.")
    else:
        raise AwinApiError(f"Awin returned an unexpected {label} response.")
    if any(not isinstance(row, Mapping) for row in rows):
        raise AwinApiError(f"Awin returned malformed {label} data.")
    return list(rows)


class AwinClient:
    def __init__(self, http, *, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        self.http = http
        self._sleep = sleep

    @staticmethod
    def _headers(token: str) -> dict[str, str]:
        value = str(token).strip()
        if not value:
            raise AwinApiError("An Awin access token is required.")
        return {
            "Authorization": f"Bearer {value}",
            "Accept": "application/json",
        }

    @staticmethod
    def _raise_for_status(status: int) -> None:
        if status in {401, 403}:
            raise AwinApiError(
                "Awin rejected the access token or the account permission is insufficient."
            )
        if status == 429:
            raise AwinApiError("Awin rate limit reached. Please try again later.")
        if status < 200 or status >= 300:
            raise AwinApiError(f"Awin API request failed with HTTP {status}.")

    async def accounts(self, *, token: str) -> list[AwinAccount]:
        response = await self.http.request(
            method="GET",
            url=f"{AWIN_API_BASE}/accounts",
            headers=self._headers(token),
            query={"type": "publisher"},
        )
        self._raise_for_status(response.status)
        try:
            payload = response.json()
        except (TypeError, ValueError) as exc:
            raise AwinApiError("Awin returned an invalid account response.") from exc

        accounts: list[AwinAccount] = []
        for row in _objects(payload, label="account"):
            account_id = _text(row.get("accountId") or row.get("id"))
            account_type = (_text(row.get("accountType") or row.get("type")) or "").lower()
            if not account_id:
                raise AwinApiError("Awin returned an account without an ID.")
            if account_type and account_type != "publisher":
                continue
            accounts.append(
                AwinAccount(
                    id=account_id,
                    name=_text(row.get("accountName") or row.get("name"))
                    or f"Publisher {account_id}",
                    account_type="publisher",
                    user_role=_text(row.get("userRole")),
                )
            )
        return accounts

    async def programmes(
        self,
        *,
        token: str,
        publisher_id: str,
        relationship: str | None = None,
    ) -> list[AwinProgramme]:
        publisher = str(publisher_id).strip()
        if not publisher:
            raise AwinApiError("A publisher account must be selected first.")
        query: dict[str, str] = {}
        if relationship:
            query["relationship"] = relationship
        response = await self.http.request(
            method="GET",
            url=f"{AWIN_API_BASE}/publishers/{publisher}/programmes",
            headers=self._headers(token),
            query=query or None,
        )
        self._raise_for_status(response.status)
        try:
            payload = response.json()
        except (TypeError, ValueError) as exc:
            raise AwinApiError("Awin returned an invalid programme response.") from exc

        result: list[AwinProgramme] = []
        for row in _objects(payload, label="programme"):
            programme_id = _text(row.get("id"))
            if not programme_id:
                raise AwinApiError("Awin returned a programme without an ID.")
            region = row.get("primaryRegion")
            country = _text(region.get("countryCode")) if isinstance(region, Mapping) else None
            result.append(
                AwinProgramme(
                    id=programme_id,
                    name=_text(row.get("name")) or f"Advertiser {programme_id}",
                    relationship=_text(row.get("relationship")),
                    status=_text(row.get("status")),
                    logo_url=_text(row.get("logoUrl")),
                    description=_text(row.get("description")),
                    country_code=country,
                    currency_code=_text(row.get("currencyCode")),
                    click_through_url=_text(row.get("clickThroughUrl")),
                )
            )
        return result

    async def offers(
        self,
        *,
        token: str,
        publisher_id: str,
        offer_type: OfferType | None = None,
        region_codes: tuple[str, ...] = (),
    ) -> AwinOfferResult:
        """Load all active offers of joined advertisers.

        Fails instead of returning a partial listing, because callers treat an
        offer that is absent from the result as no longer available.
        """
        publisher = str(publisher_id).strip()
        if not publisher:
            raise AwinApiError("A publisher account must be selected first.")
        filters: dict[str, Any] = {
            "membership": "joined",
            "status": "active",
            "type": offer_type.value if offer_type else "all",
        }
        if region_codes:
            filters["regionCodes"] = list(region_codes)

        offers: dict[str, Offer] = {}
        seen: set[str] = set()
        skipped = 0
        for page in range(1, MAX_OFFER_PAGES + 1):
            if page > OFFER_PAGES_WITHOUT_WAIT:
                await self._sleep(SECONDS_BETWEEN_OFFER_PAGES)
            rows = await self._offer_page(token, publisher, filters, page)
            page_ids = {_text(row.get("promotionId")) or "" for row in rows}
            if rows and page_ids <= seen:
                raise AwinApiError("Awin repeated an offer page. The listing is incomplete.")
            seen |= page_ids
            for row in rows:
                try:
                    offer = parse_offer(row)
                except ValueError:
                    skipped += 1
                    continue
                offers[offer.id] = offer
            if len(rows) < OFFER_PAGE_SIZE:
                return AwinOfferResult(tuple(offers.values()), skipped)
        raise AwinApiError("Awin returned too many offer pages. The listing is incomplete.")

    async def _offer_page(
        self,
        token: str,
        publisher: str,
        filters: Mapping[str, Any],
        page: int,
    ) -> list[Mapping[str, Any]]:
        response = await self.http.request(
            method="POST",
            url=f"{AWIN_API_BASE}/publisher/{publisher}/promotions",
            headers=self._headers(token),
            json_body={
                "filters": dict(filters),
                "pagination": {"page": page, "pageSize": OFFER_PAGE_SIZE},
            },
            timeout_seconds=OFFER_TIMEOUT_SECONDS,
        )
        self._raise_for_status(response.status)
        try:
            payload = response.json()
        except (TypeError, ValueError) as exc:
            raise AwinApiError("Awin returned an invalid offer response.") from exc
        rows = payload.get("data") if isinstance(payload, Mapping) else payload
        if not isinstance(rows, list) or any(not isinstance(row, Mapping) for row in rows):
            raise AwinApiError("Awin returned an unexpected offer response.")
        return rows
