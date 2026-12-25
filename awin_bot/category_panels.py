"""Menus for categories: partners, channel, rules, preview, start and pause."""

from __future__ import annotations

import io
import json
import re
import unicodedata
from collections.abc import Callable

import discord
from discord import ui

from .awin_api import AwinProgramme
from .categories import (
    MAX_INTERVAL_SECONDS,
    MAX_POSTS_PER_DAY,
    MIN_INTERVAL_SECONDS,
    Category,
    PartnerGroup,
    export_file,
)
from .channels import find_or_create_channel, missing_permissions, require_post_channel
from .panels import (
    MAX_OPTIONS,
    Callback,
    FormModal,
    Panel,
    Services,
    clean,
    offer_embed,
    show,
)
from .posting import ChannelUnavailableError
from .presets import COUPON_CATEGORY, COUPON_CHANNEL
from .rendering import render_offer

MAX_FILE_BYTES = 256 * 1024
HISTORY_ENTRIES = 10

RESULTS = {
    "sent": "posted",
    "changed": "nothing posted, because the category changed meanwhile",
    "no-partners": "nothing posted, no partner is in use",
    "no-offers": "nothing posted, no matching offers right now",
    "all-posted": "nothing posted, all current offers were already posted",
    "daily-limit": "nothing posted, the daily limit is reached",
    "offers-stale": "nothing posted, the offers could not be refreshed for a day",
    "channel-unavailable": "⚠️ nothing posted, the bot cannot post in the channel",
    "unconfirmed": "⚠️ Discord did not confirm the post, so it will not be repeated",
}
SHOPS = {
    "international": ("International shops only", ["international"]),
    "both": ("International and German shops", ["international", "german"]),
    "german": ("German shops only", ["german"]),
}


def interval_text(seconds: int) -> str:
    if seconds % 3600:
        return f"every {seconds // 60} minutes"
    hours = seconds // 3600
    return "every hour" if hours == 1 else f"every {hours} hours"


def _shops(category: Category) -> str:
    if len(category.groups) == 2:
        return "both"
    return category.groups[0].value


class CategoriesPanel(Panel):
    def __init__(
        self, services: Services, *, home: Callable[[], Panel] | None = None, notice: str = ""
    ) -> None:
        super().__init__(services)
        self.home = home
        self.notice = notice

    def _again(self, notice: str = "") -> CategoriesPanel:
        return CategoriesPanel(self.services, home=self.home, notice=notice)

    def _detail(self, category_id: str, notice: str = "") -> CategoryPanel:
        return CategoryPanel(self.services, category_id, back=self._again, notice=notice)

    async def load(self, interaction: discord.Interaction) -> None:
        categories = self.services.database.categories(interaction.guild_id)
        lines = ["## Categories"]
        if self.notice:
            lines.append(self.notice)
        if not categories:
            lines.append(
                "A category posts offers of chosen partners in one channel, for example Gaming."
            )
        for category in categories:
            channel = f"<#{category.channel_id}>" if category.channel_id else "no channel yet"
            state = "▶️" if category.enabled else "⏸️"
            lines.append(f"{state} **{clean(category.name, 40)}** · {channel}")
        self.content = "\n".join(lines)
        if categories:
            self.select(
                "Open a category",
                [
                    discord.SelectOption(
                        label=category.name,
                        value=category.id,
                        description="Active" if category.enabled else "Paused",
                    )
                    for category in categories
                ],
                self._open,
                row=0,
            )
        self.button("New category", self._new, style=discord.ButtonStyle.primary, row=1)
        self.button("Import file", self._import, row=1)
        if all(category.id != COUPON_CATEGORY for category in categories):
            self.button("Set up coupon channel", self._coupons, row=2)
        if any(category.enabled for category in categories):
            self.button("Pause all", self._pause_all, style=discord.ButtonStyle.danger, row=1)
        if self.home:
            self.button("Back", self.goto(self.home), row=1)

    async def _open(self, interaction: discord.Interaction, values: list[str]) -> None:
        await show(interaction, self._detail(values[0]))

    async def _new(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(NewCategoryModal(self))

    async def _coupons(self, interaction: discord.Interaction) -> None:
        """Create the coupon category and its channel. Posting still needs Start."""
        await interaction.response.defer()
        guild_id, posting = interaction.guild_id, self.services.posting
        if self.services.database.category(guild_id, COUPON_CATEGORY):
            raise ValueError("The coupon category already exists. Open it in the list.")
        category = posting.import_file(guild_id, self.services.coupons)
        await self.services.offers.add_new_partners(guild_id)
        detail = self._detail(category.id)
        channel_id = await find_or_create_channel(interaction.guild, COUPON_CHANNEL)
        if channel_id is None:
            notice = (
                f"The bot may not create channels. Create **#{COUPON_CHANNEL}** and choose it here."
            )
            await show(interaction, ChannelPanel(detail, notice=notice))
            return
        try:
            await posting.set_channel(guild_id, category.id, channel_id)
        except ChannelUnavailableError as error:
            await show(interaction, ChannelPanel(detail, notice=f"⚠️ {error}"))
            return
        await show(interaction, PreviewPanel(detail))

    async def _import(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ImportModal(self))

    async def _pause_all(self, interaction: discord.Interaction) -> None:
        for category in self.services.database.categories(interaction.guild_id):
            if category.enabled:
                self.services.posting.pause(interaction.guild_id, category.id)
        await show(interaction, self._again("⏸️ All categories are paused."))


class NewCategoryModal(FormModal, title="New category"):
    name: ui.TextInput = ui.TextInput(label="Name", placeholder="Gaming", max_length=80)

    def __init__(self, panel: CategoriesPanel) -> None:
        super().__init__()
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction) -> None:
        name = str(self.name.value)
        plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
        category_id = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:32].strip("-")
        if not category_id:
            raise ValueError("The name needs at least one letter or digit.")
        self.panel.services.posting.create(interaction.guild_id, category_id, name)
        await show(interaction, self.panel._detail(category_id))


class ImportModal(FormModal, title="Import category file"):
    file: ui.Label = ui.Label(
        text="Category file",
        description="A JSON file that this bot exported. A category with the same id is replaced.",
        component=ui.FileUpload(min_values=1, max_values=1),
    )

    def __init__(self, panel: CategoriesPanel) -> None:
        super().__init__()
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction) -> None:
        attachment = self.file.component.values[0]
        if attachment.size > MAX_FILE_BYTES:
            raise ValueError("The file is too large for a category file.")
        await interaction.response.defer()
        try:
            value = json.loads(await attachment.read())
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
            raise ValueError("The file does not contain valid JSON.") from None
        category = self.panel.services.posting.import_file(interaction.guild_id, value)
        await show(interaction, self.panel._detail(category.id, "✅ Imported and paused."))


class CategoryPanel(Panel):
    def __init__(
        self,
        services: Services,
        category_id: str,
        *,
        back: Callable[[], Panel],
        notice: str = "",
    ) -> None:
        super().__init__(services)
        self.category_id = category_id
        self.back = back
        self.notice = notice

    def again(self, notice: str = "") -> CategoryPanel:
        return CategoryPanel(self.services, self.category_id, back=self.back, notice=notice)

    async def load(self, interaction: discord.Interaction) -> None:
        guild_id = interaction.guild_id
        category = self.services.posting.get(guild_id, self.category_id)
        run = self.services.database.category_run(guild_id, category.id)
        used = len(category.advertiser_ids)
        unused = len(category.partners) - used
        regions = ", ".join(category.region_codes) or "all"
        partners = f"{used} in use"
        if unused:
            partners += f", {unused} switched off by the shop rule"
        lines = [f"## {clean(category.name, 80)}"]
        if self.notice:
            lines.append(self.notice)
        lines += [
            f"**Status:** {'▶️ Active' if category.enabled else '⏸️ Paused'}",
            f"**Channel:** {f'<#{category.channel_id}>' if category.channel_id else 'not chosen'}",
            f"**Partners:** {partners}",
            (
                f"**Rhythm:** {interval_text(category.interval_seconds)},"
                f" at most {category.max_posts_per_day} posts in 24 hours"
            ),
            f"**Rules:** {SHOPS[_shops(category)][0]}, regions: {_limit(regions, 200)}"
            + (", vouchers only" if category.vouchers_only else ""),
        ]
        if run.last_run_at:
            result = RESULTS.get(run.last_result, run.last_result)
            lines.append(f"**Last run:** <t:{run.last_run_at}:R>, {result}")
        if category.enabled and run.next_run_at:
            lines.append(f"**Next run:** <t:{run.next_run_at}:R>")
        lines.append(f"-# {self._next_step(category)}")
        self.content = "\n".join(lines)

        primary, normal = discord.ButtonStyle.primary, discord.ButtonStyle.secondary
        ready = category.channel_id is not None and used > 0
        self.button(
            "Partners", self._partners, style=normal if category.partners else primary, row=0
        )
        choose_channel = bool(category.partners) and category.channel_id is None
        self.button(
            "Channel",
            self.goto(lambda: ChannelPanel(self)),
            style=primary if choose_channel else normal,
            row=0,
        )
        self.button("Rules", self.goto(lambda: RulesPanel(self)), row=0)
        self.button(
            "Preview",
            self.goto(lambda: PreviewPanel(self)),
            style=primary if ready and not category.enabled else normal,
            disabled=not ready,
            row=1,
        )
        if category.enabled:
            self.button("Pause", self._pause, style=discord.ButtonStyle.danger, row=1)
        self.button("History", self.goto(lambda: HistoryPanel(self)), row=1)
        self.button("Export file", self._export, row=2)
        self.button("Delete", self.goto(lambda: DeletePanel(self)), row=2)
        self.button("Back", self.goto(self.back), row=2)

    @staticmethod
    def _next_step(category: Category) -> str:
        if not category.partners:
            return "Next step: choose the partners."
        if not category.advertiser_ids:
            return "Next step: open Rules, because the shop rule switches off all chosen partners."
        if category.channel_id is None:
            return "Next step: choose the channel."
        if not category.enabled:
            return "Next step: open the preview and start automatic posting there."
        return "The bot posts by itself. Changes apply from the next post."

    async def _partners(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        partners = await self.services.offers.partners(interaction.guild_id)
        await show(interaction, PartnersPanel(self, partners))

    async def _pause(self, interaction: discord.Interaction) -> None:
        self.services.posting.pause(interaction.guild_id, self.category_id)
        await show(interaction, self.again("⏸️ Paused. Nothing is posted until you start again."))

    async def _export(self, interaction: discord.Interaction) -> None:
        category = self.services.posting.get(interaction.guild_id, self.category_id)
        data = json.dumps(export_file(category), ensure_ascii=False, indent=2).encode("utf-8")
        await interaction.response.send_message(
            "The file contains the partners and rules, but no channel.",
            file=discord.File(io.BytesIO(data), f"{category.id}.json"),
            ephemeral=True,
        )


class PartnersPanel(Panel):
    """Joined partners in pages. A selection replaces the partners of the shown page."""

    def __init__(
        self, parent: CategoryPanel, programmes: list[AwinProgramme], *, page: int = 0
    ) -> None:
        super().__init__(parent.services)
        self.parent_panel = parent
        self.programmes = programmes
        self.page = page
        self.shown: list[str] = []

    def _at(self, page: int) -> Callback:
        return self.goto(lambda: PartnersPanel(self.parent_panel, self.programmes, page=page))

    async def load(self, interaction: discord.Interaction) -> None:
        guild_id = interaction.guild_id
        category = self.services.posting.get(guild_id, self.parent_panel.category_id)
        chosen = {partner.advertiser_id: partner for partner in category.partners}
        joined = {programme.id: programme for programme in self.programmes}
        # A partner that ended the cooperation stays visible, so it can be removed.
        rows = [(item.id, item.name, _country(item)) for item in self.programmes]
        rows += [
            (partner.advertiser_id, partner.name or partner.advertiser_id, "no longer joined")
            for partner in category.partners
            if partner.advertiser_id not in joined
        ]
        counts: dict[str, int] = {}
        for offer in self.services.database.offers(guild_id):
            counts[offer.advertiser_id] = counts.get(offer.advertiser_id, 0) + 1
        rows.sort(key=lambda row: -counts.get(row[0], 0))
        pages = max(1, -(-len(rows) // MAX_OPTIONS))
        self.page = min(self.page, pages - 1)
        shown = rows[self.page * MAX_OPTIONS : (self.page + 1) * MAX_OPTIONS]
        self.shown = [row[0] for row in shown]
        names = [clean(partner.name or partner.advertiser_id, 40) for partner in category.partners]
        self.content = (
            f"## Partners of {clean(category.name, 80)}\n"
            f"Partners with current offers come first. Page {self.page + 1} of {pages}.\n"
            f"**New partners:** {'added automatically' if category.auto_partners else 'not added'}\n"
            f"**Chosen:** {_limit(', '.join(names) or 'none', 1400)}"
        )
        if shown:
            self.select(
                "Choose partners",
                [
                    discord.SelectOption(
                        label=name[:100],
                        value=partner_id,
                        description=f"{info} · {counts.get(partner_id, 0)} offers",
                        default=partner_id in chosen,
                    )
                    for partner_id, name, info in shown
                ],
                self._selected,
                min_values=0,
                max_values=len(shown),
                row=0,
            )
        else:
            self.content += "\nThis Awin account has no joined partners yet."
        if pages > 1:
            self.button("◀", self._at(self.page - 1), row=1, disabled=self.page == 0)
            self.button("▶", self._at(self.page + 1), row=1, disabled=self.page + 1 >= pages)
        self.button(
            "Do not add new partners"
            if category.auto_partners
            else "Add new partners automatically",
            self._toggle_auto,
            row=1,
        )
        self.button("Done", self.goto(self.parent_panel.again), row=1)

    async def _toggle_auto(self, interaction: discord.Interaction) -> None:
        category = self.services.posting.get(interaction.guild_id, self.parent_panel.category_id)
        changes: dict = {"autoPartners": not category.auto_partners}
        if not category.auto_partners:
            # Partners that are not chosen now stay out. Only later ones are new.
            chosen = {partner.advertiser_id for partner in category.partners}
            joined = {programme.id for programme in self.programmes}
            changes["excludedPartners"] = sorted((category.excluded_ids | joined) - chosen)
        self.services.posting.update(interaction.guild_id, category.id, changes)
        await show(interaction, PartnersPanel(self.parent_panel, self.programmes, page=self.page))

    async def _selected(self, interaction: discord.Interaction, values: list[str]) -> None:
        category = self.services.posting.get(interaction.guild_id, self.parent_panel.category_id)
        stored = {partner.advertiser_id: partner.to_dict() for partner in category.partners}
        joined = {programme.id: programme for programme in self.programmes}
        partners = {key: value for key, value in stored.items() if key not in self.shown}
        for partner_id in values:
            programme = joined.get(partner_id)
            if partner_id in stored:
                partners[partner_id] = stored[partner_id]
                continue
            group = PartnerGroup.suggest(programme.country_code) or PartnerGroup.INTERNATIONAL
            partners[partner_id] = {
                "advertiserId": partner_id,
                "name": programme.name,
                "group": group.value,
            }
        excluded = category.excluded_ids - set(values)
        if category.auto_partners:
            excluded |= set(self.shown) - set(values)
        self.services.posting.update(
            interaction.guild_id,
            category.id,
            {"partners": list(partners.values()), "excludedPartners": sorted(excluded)},
        )
        await show(interaction, PartnersPanel(self.parent_panel, self.programmes, page=self.page))


class ChannelPanel(Panel):
    def __init__(
        self,
        parent: CategoryPanel,
        *,
        page: int | None = None,
        search: str = "",
        notice: str = "",
    ) -> None:
        super().__init__(parent.services)
        self.parent_panel = parent
        self.notice = notice
        self.page = page
        self.search = search

    def _at(self, page: int) -> Callback:
        return self.goto(lambda: ChannelPanel(self.parent_panel, page=page, search=self.search))

    async def load(self, interaction: discord.Interaction) -> None:
        category = self.services.posting.get(interaction.guild_id, self.parent_panel.category_id)
        channels = [
            channel
            for _, group in interaction.guild.by_category()
            for channel in group
            if isinstance(channel, discord.TextChannel)
            and self.search.casefold() in channel.name.casefold()
        ]
        pages = max(1, -(-len(channels) // MAX_OPTIONS))
        if self.page is None:
            # Open the list where the user is likely to look.
            focus = category.channel_id or interaction.channel_id
            index = next((i for i, item in enumerate(channels) if item.id == focus), 0)
            self.page = index // MAX_OPTIONS
        self.page = min(self.page, pages - 1)
        shown = channels[self.page * MAX_OPTIONS : (self.page + 1) * MAX_OPTIONS]
        lines = [
            f"## Channel for {clean(category.name, 80)}",
            f"**Now:** {f'<#{category.channel_id}>' if category.channel_id else 'not chosen'}",
        ]
        if self.notice:
            lines.insert(1, self.notice)
        if self.search:
            lines.append(f"**Search:** {clean(self.search, 50)}, {len(channels)} found")
        lines.append(f"Page {self.page + 1} of {pages}. 🔒 means the bot cannot post there yet.")
        self.content = "\n".join(lines)
        if shown:
            self.select(
                "Choose a channel",
                [
                    discord.SelectOption(
                        label=f"{'🔒' if missing_permissions(item) else '#'} {item.name}"[:100],
                        value=str(item.id),
                        description=item.category.name[:100] if item.category else None,
                    )
                    for item in shown
                ],
                self._selected,
                row=0,
            )
        self.button("Use this channel", self._current, style=discord.ButtonStyle.primary, row=1)
        self.button("Search", self._search, row=1)
        if pages > 1:
            self.button("◀", self._at(self.page - 1), row=1, disabled=self.page == 0)
            self.button("▶", self._at(self.page + 1), row=1, disabled=self.page + 1 >= pages)
        self.button("Back", self.goto(self.parent_panel.again), row=1)

    async def _selected(self, interaction: discord.Interaction, values: list[str]) -> None:
        await self._use(interaction, int(values[0]))

    async def _current(self, interaction: discord.Interaction) -> None:
        await self._use(interaction, interaction.channel_id)

    async def _use(self, interaction: discord.Interaction, channel_id: int) -> None:
        require_post_channel(interaction.guild, channel_id)
        await self.services.posting.set_channel(
            interaction.guild_id, self.parent_panel.category_id, channel_id
        )
        await show(interaction, self.parent_panel.again("✅ Channel saved."))

    async def _search(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ChannelSearchModal(self.parent_panel))


class ChannelSearchModal(FormModal, title="Search channel"):
    name: ui.TextInput = ui.TextInput(
        label="Part of the channel name", required=False, max_length=100
    )

    def __init__(self, parent: CategoryPanel) -> None:
        super().__init__()
        self.parent_panel = parent

    async def on_submit(self, interaction: discord.Interaction) -> None:
        # Discord writes channel names with hyphens.
        search = str(self.name.value).strip().lstrip("#").replace(" ", "-")
        await show(interaction, ChannelPanel(self.parent_panel, search=search))


class RulesPanel(Panel):
    def __init__(self, parent: CategoryPanel) -> None:
        super().__init__(parent.services)
        self.parent_panel = parent

    async def load(self, interaction: discord.Interaction) -> None:
        category = self.services.posting.get(interaction.guild_id, self.parent_panel.category_id)
        regions = ", ".join(category.region_codes) or "all"
        self.content = (
            f"## Rules of {clean(category.name, 80)}\n"
            f"**Rhythm:** {interval_text(category.interval_seconds)}\n"
            f"**Limit:** {category.max_posts_per_day} posts in 24 hours\n"
            f"**Regions:** {_limit(regions, 1000)}\n"
            f"**Offers:** {'vouchers only' if category.vouchers_only else 'offers and vouchers'}\n"
            "-# A shop counts as German if Awin lists Germany as its main region."
        )
        current = _shops(category)
        self.select(
            "Which shops",
            [
                discord.SelectOption(label=label, value=key, default=key == current)
                for key, (label, _) in SHOPS.items()
            ],
            self._shops_selected,
            row=0,
        )
        self.button("Edit", self._edit, style=discord.ButtonStyle.primary, row=1)
        self.button(
            "Allow all offers" if category.vouchers_only else "Vouchers only",
            self._toggle_vouchers,
            row=1,
        )
        self.button("Back", self.goto(self.parent_panel.again), row=1)

    async def _shops_selected(self, interaction: discord.Interaction, values: list[str]) -> None:
        await self.save(interaction, {"groups": SHOPS[values[0]][1]})

    async def _toggle_vouchers(self, interaction: discord.Interaction) -> None:
        category = self.services.posting.get(interaction.guild_id, self.parent_panel.category_id)
        await self.save(interaction, {"vouchersOnly": not category.vouchers_only})

    async def _edit(self, interaction: discord.Interaction) -> None:
        category = self.services.posting.get(interaction.guild_id, self.parent_panel.category_id)
        await interaction.response.send_modal(RulesModal(self, category))

    async def save(self, interaction: discord.Interaction, changes: dict) -> None:
        self.services.posting.update(interaction.guild_id, self.parent_panel.category_id, changes)
        await show(interaction, RulesPanel(self.parent_panel))


class RulesModal(FormModal, title="Edit rules"):
    def __init__(self, panel: RulesPanel, category: Category) -> None:
        super().__init__()
        self.panel = panel
        self.name: ui.TextInput = ui.TextInput(
            label="Category name", default=category.name, max_length=80
        )
        self.hours: ui.TextInput = ui.TextInput(
            label="Hours between two posts (0.25 to 168)",
            default=f"{category.interval_seconds / 3600:g}",
            max_length=8,
        )
        self.limit: ui.TextInput = ui.TextInput(
            label=f"Most posts in 24 hours (1 to {MAX_POSTS_PER_DAY})",
            default=str(category.max_posts_per_day),
            max_length=2,
        )
        self.regions: ui.TextInput = ui.TextInput(
            label="Regions, empty for all",
            placeholder="GB, US",
            default=", ".join(category.region_codes),
            required=False,
            max_length=1000,
        )
        for item in (self.name, self.hours, self.limit, self.regions):
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        hours = str(self.hours.value).strip().replace(",", ".")
        # At most four digits, so the number cannot become infinite.
        seconds = round(float(hours) * 3600) if re.fullmatch(r"\d{1,3}(\.\d+)?", hours) else 0
        if not MIN_INTERVAL_SECONDS <= seconds <= MAX_INTERVAL_SECONDS:
            raise ValueError("The hours between two posts must be a number from 0.25 to 168.")
        limit = str(self.limit.value).strip()
        if not re.fullmatch(r"[0-9]{1,2}", limit) or not 1 <= int(limit) <= MAX_POSTS_PER_DAY:
            raise ValueError(f"The daily limit must be a number from 1 to {MAX_POSTS_PER_DAY}.")
        regions = re.split(r"[\s,;]+", str(self.regions.value).strip())
        regions = [code for code in regions if code]
        if any(not re.fullmatch(r"[A-Za-z]{2}", code) for code in regions):
            raise ValueError("Write regions as two-letter country codes, such as GB, US.")
        await self.panel.save(
            interaction,
            {
                "name": str(self.name.value),
                "intervalSeconds": seconds,
                "maxPostsPerDay": int(limit),
                "regionCodes": regions,
            },
        )


class PreviewPanel(Panel):
    def __init__(self, parent: CategoryPanel, *, notice: str = "") -> None:
        super().__init__(parent.services)
        self.parent_panel = parent
        self.notice = notice
        self.token: str | None = None
        self.offer_id: str | None = None

    async def load(self, interaction: discord.Interaction) -> None:
        preview = self.services.posting.preview(interaction.guild_id, self.parent_panel.category_id)
        category, choice = preview.category, preview.choice
        self.token = preview.token
        lines = [self.notice] if self.notice else []
        if choice.offer is None:
            text = RESULTS[choice.reason].removeprefix("nothing posted, ")
            lines.append(f"**No post right now:** {text}.")
        else:
            self.offer_id = choice.offer.id
            rendered = render_offer(choice.offer)
            lines.append(
                f"-# Preview of the next post in <#{category.channel_id}>."
                f" Offers waiting: {choice.available}."
            )
        if not category.enabled:
            lines.append(
                f"-# **Start** posts {interval_text(category.interval_seconds)}, at most"
                f" {category.max_posts_per_day} times in 24 hours. The first post comes at once,"
                " unless the last one was too recent."
            )
        if choice.offer is not None:
            lines.append(rendered["content"])
            self.embeds = [offer_embed(rendered)]
            self.link(**rendered["button"], row=0)
        self.content = "\n".join(lines)
        if not category.enabled:
            self.button(
                "Start",
                self._start,
                style=discord.ButtonStyle.success,
                disabled=self.token is None,
                row=1,
            )
        self.button("Post this once now", self._post, disabled=choice.offer is None, row=1)
        self.button("Back", self.goto(self.parent_panel.again), row=1)

    async def _start(self, interaction: discord.Interaction) -> None:
        await self.services.posting.start(
            interaction.guild_id, self.parent_panel.category_id, self.token
        )
        await show(interaction, self.parent_panel.again("▶️ Started. Pause it here at any time."))

    async def _post(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        outcome = await self.services.posting.run(
            interaction.guild_id, self.parent_panel.category_id, expected_offer_id=self.offer_id
        )
        if outcome.result == "changed":
            notice = "⚠️ Nothing was posted, because the next offer has changed. Here it is."
            await show(interaction, PreviewPanel(self.parent_panel, notice=notice))
            return
        text = "✅ Posted." if outcome.result == "sent" else f"{RESULTS[outcome.result]}."
        await show(interaction, self.parent_panel.again(text[0].upper() + text[1:]))


class HistoryPanel(Panel):
    def __init__(self, parent: CategoryPanel) -> None:
        super().__init__(parent.services)
        self.parent_panel = parent

    async def load(self, interaction: discord.Interaction) -> None:
        category = self.services.posting.get(interaction.guild_id, self.parent_panel.category_id)
        entries = self.services.database.history(
            interaction.guild_id, category.id, limit=HISTORY_ENTRIES
        )
        lines = [f"## Latest posts of {clean(category.name, 80)}"]
        for entry in entries:
            if entry.message_id:
                url = (
                    f"https://discord.com/channels/{interaction.guild_id}"
                    f"/{entry.channel_id}/{entry.message_id}"
                )
                state = f"[open]({url})"
            else:
                state = "⚠️ not confirmed"
            lines.append(f"<t:{entry.posted_at}:f> · {clean(entry.title, 50)} · {state}")
        if not entries:
            lines.append("Nothing was posted yet.")
        self.content = "\n".join(lines)
        self.button("Back", self.goto(self.parent_panel.again))


class DeletePanel(Panel):
    def __init__(self, parent: CategoryPanel) -> None:
        super().__init__(parent.services)
        self.parent_panel = parent

    async def load(self, interaction: discord.Interaction) -> None:
        category = self.services.posting.get(interaction.guild_id, self.parent_panel.category_id)
        self.content = (
            f"## Delete {clean(category.name, 80)}?\n"
            "The settings are lost unless you export them first. Posts in Discord stay."
        )
        self.button("Delete for good", self._delete, style=discord.ButtonStyle.danger)
        self.button("Back", self.goto(self.parent_panel.again))

    async def _delete(self, interaction: discord.Interaction) -> None:
        self.services.posting.delete(interaction.guild_id, self.parent_panel.category_id)
        await show(interaction, self.parent_panel.back())


def _country(programme: AwinProgramme) -> str:
    return programme.country_code or "region unknown"


def _limit(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"
