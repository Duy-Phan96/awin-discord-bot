import json

import pytest

from awin_bot.categories import PartnerGroup, export_file, parse_file, parse_settings

FILE = {
    "format": "awin-affiliate-category",
    "version": 1,
    "id": "gaming",
    "name": "Gaming",
    "partners": [
        {"advertiserId": "10", "name": "Pixel Shop"},
        {"advertiserId": "11", "group": "german"},
    ],
}


def test_new_categories_are_paused_and_international():
    category = parse_file(FILE)

    assert not category.enabled
    assert category.channel_id is None
    assert category.advertiser_ids == {"10"}
    both = parse_settings({"groups": ["german", "international"]}, base=category)
    assert both.advertiser_ids == {"10", "11"}


@pytest.mark.parametrize(
    ("country", "group"),
    [("DE", PartnerGroup.GERMAN), ("GB", PartnerGroup.INTERNATIONAL), (None, None)],
)
def test_group_is_suggested_from_the_primary_region(country, group):
    assert PartnerGroup.suggest(country) is group


def test_edit_keeps_settings_that_were_not_sent():
    category = parse_settings({"maxPostsPerDay": 7}, base=parse_file(FILE))
    edited = parse_settings({"vouchersOnly": True}, base=category)

    assert edited.max_posts_per_day == 7
    assert edited.vouchers_only
    assert len(edited.partners) == 2


def test_export_can_be_imported_again():
    category = parse_settings({"regionCodes": ["de", "US"]}, base=parse_file(FILE))
    file = json.loads(json.dumps(export_file(category)))

    assert not {"channelId", "enabled"} & set(file)
    assert file["regionCodes"] == ["DE", "US"]
    assert parse_file(file) == category


def test_the_partner_intake_is_part_of_the_file_only_if_used():
    category = parse_file(FILE)
    assert not {"autoPartners", "excludedPartners"} & set(export_file(category))
    category = parse_settings({"autoPartners": True, "excludedPartners": ["9"]}, base=category)
    assert parse_file(export_file(category)) == category


@pytest.mark.parametrize(
    "changes",
    [
        {"format": "other"},
        {"version": 2},
        {"version": True},
        {"id": "Gaming!"},
        {"name": ""},
        {"name": None},
        {"partners": None},
        {"partners": [{"advertiserId": "abc"}]},
        {"partners": [{"advertiserId": "1"}, {"advertiserId": "1"}]},
        {"partners": [{"advertiserId": "1", "group": "french"}]},
        {"groups": []},
        {"regionCodes": ["Germany"]},
        {"regionCodes": "DE"},
        {"vouchersOnly": "yes"},
        {"autoPartners": 1},
        {"excludedPartners": ["abc"]},
        {"intervalSeconds": 60},
        {"maxPostsPerDay": True},
        {"maxPostsPerDay": 25},
        {"channelId": 5},
        {"enabled": True},
    ],
)
def test_invalid_files_are_rejected(changes):
    with pytest.raises(ValueError):
        parse_file({**FILE, **changes})
