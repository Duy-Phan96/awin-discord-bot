"""Ready-made categories that the menu sets up with one click."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .categories import CATEGORY_FILE_FORMAT, CATEGORY_FILE_VERSION

COUPON_CHANNEL = "random-coupons"
COUPON_CATEGORY = "random-coupons"


def coupon_file(*, excluded: Iterable[str] = (), english: Iterable[str] = ()) -> dict[str, Any]:
    """Return the category file for vouchers of all partners.

    Shops from Germany stay switched off by the default shop rule, because their texts are
    mostly German. ``english`` lists those that count as international nevertheless.
    """
    return {
        "format": CATEGORY_FILE_FORMAT,
        "version": CATEGORY_FILE_VERSION,
        "id": COUPON_CATEGORY,
        "name": "Random Coupons",
        "vouchersOnly": True,
        "autoPartners": True,
        "partners": [{"advertiserId": item, "group": "international"} for item in english],
        "excludedPartners": list(excluded),
    }
