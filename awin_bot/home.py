"""Start menu, Awin account and offers."""

from __future__ import annotations

import time
from collections.abc import Sequence

import discord

from .awin_api import AwinAccount
from .category_panels import CategoriesPanel
from .offer_service import is_stale, live_offers
from .offers import Offer
from .panels import MAX_OPTIONS, Callback, Panel, Services, clean, offer_embed, show
from .rendering import render_offer

OFFERS_PER_PAGE = 10


class HomePanel(Panel):
    def __init__(self, services: Services, *, notice: str = "") -> None:
        super().__init__(services)
        self.notice = notice

    async def load(self, interaction: discord.Interaction) -> None:
        now = int(time.time())
        account = self.services.database.account(interaction.guild_id)
        lines = ["## Awin offers"]
        if self.notice:
            lines.append(self.notice)
        if account is None:
            lines.append("Awin is not connected yet. Press **Connect Awin** to start.")
            self.button("Connect Awin", self._connect, style=discord.ButtonStyle.primary)
            self.content = "\n".join(lines)
            return

        offers = live_offers(self.services.database.offers(interaction.guild_id), now=now)
        partners = len({offer.advertiser_id for offer in offers})
        lines.append(f"**Account:** {clean(account.publisher_name, 80)}")
        lines.append(f"**Current offers:** {len(offers)} from {partners} partners")
        categories = self.services.database.categories(interaction.guild_id)
        active = sum(category.enabled for category in categories)
        lines.append(f"**Categories:** {active} of {len(categories)} active")
        refreshed = f"<t:{account.synced_at}:R>" if account.synced_at else "never"
        lines.append(f"**Last refresh:** {refreshed}, repeats every 6 hours")
        if account.last_error:
            lines.append(f"⚠️ The latest refresh failed: {account.last_error}")
        elif is_stale(account, now=now):
            lines.append("⚠️ The offers are older than a day. Press **Refresh**.")
        self.button(
            "Offers",
            self.goto(lambda: OffersPanel(self.services)),
            style=discord.ButtonStyle.primary,
            disabled=not offers,
        )
        self.button("Categories", self.goto(self._categories), style=discord.ButtonStyle.primary)
        self.button("Refresh", self._refresh)
        self.button("Awin account", self._connect)
        self.content = "\n".join(lines)

    def _categories(self) -> Panel:
        return CategoriesPanel(self.services, home=lambda: HomePanel(self.services))

    async def _refresh(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        result = await self.services.offers.sync(interaction.guild_id)
        notice = f"✅ Refreshed: {result.found} offers, {result.new} new."
        if result.skipped:
            notice += f" {result.skipped} were unusable and left out."
        await show(interaction, HomePanel(self.services, notice=notice))

    async def _connect(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        accounts = await self.services.offers.accounts()
        if len(accounts) == 1:
            await select_account(interaction, self.services, accounts[0])
        else:
            await show(interaction, AccountPanel(self.services, accounts))


async def select_account(
    interaction: discord.Interaction, services: Services, account: AwinAccount
) -> None:
    services.database.select_account(interaction.guild_id, account.id, account.name)
    result = await services.offers.sync(interaction.guild_id)
    await show(
        interaction, HomePanel(services, notice=f"✅ Connected. {result.found} offers found.")
    )


class AccountPanel(Panel):
    def __init__(self, services: Services, accounts: Sequence[AwinAccount]) -> None:
        super().__init__(services)
        self.accounts = {account.id: account for account in accounts[:MAX_OPTIONS]}

    async def load(self, interaction: discord.Interaction) -> None:
        self.content = "## Awin account\nChoose the publisher account that earns the commission."
        self.select(
            "Choose an account",
            [
                discord.SelectOption(label=item.name[:100], value=item.id, description=item.id)
                for item in self.accounts.values()
            ],
            self._selected,
        )
        self.button("Back", self.goto(lambda: HomePanel(self.services)))

    async def _selected(self, interaction: discord.Interaction, values: list[str]) -> None:
        await interaction.response.defer()
        await select_account(interaction, self.services, self.accounts[values[0]])


class OffersPanel(Panel):
    def __init__(self, services: Services, *, page: int = 0, vouchers_only: bool = False) -> None:
        super().__init__(services)
        self.page = page
        self.vouchers_only = vouchers_only

    def _at(self, page: int) -> Callback:
        return self.goto(
            lambda: OffersPanel(self.services, page=page, vouchers_only=self.vouchers_only)
        )

    async def load(self, interaction: discord.Interaction) -> None:
        offers = live_offers(
            self.services.database.offers(interaction.guild_id),
            now=int(time.time()),
            vouchers_only=self.vouchers_only,
        )
        pages = max(1, -(-len(offers) // OFFERS_PER_PAGE))
        self.page = min(self.page, pages - 1)
        start = self.page * OFFERS_PER_PAGE
        shown = offers[start : start + OFFERS_PER_PAGE]
        lines = [
            f"## {'Vouchers' if self.vouchers_only else 'Offers'}",
            f"{len(offers)} current, page {self.page + 1} of {pages}",
        ]
        lines += [_offer_line(offer) for offer in shown]
        self.content = "\n".join(lines)
        if shown:
            self.select(
                "Preview an offer",
                [
                    discord.SelectOption(
                        label=offer.title[:100],
                        value=offer.id[:100],
                        description=(offer.advertiser_name or offer.advertiser_id)[:100],
                    )
                    for offer in shown
                ],
                self._preview,
                row=0,
            )
        self.button("◀", self._at(self.page - 1), row=1, disabled=self.page == 0)
        self.button("▶", self._at(self.page + 1), row=1, disabled=self.page + 1 >= pages)
        self.button(
            "Show all offers" if self.vouchers_only else "Vouchers only",
            self.goto(lambda: OffersPanel(self.services, vouchers_only=not self.vouchers_only)),
            row=1,
        )
        self.button("Back", self.goto(lambda: HomePanel(self.services)), row=1)

    async def _preview(self, interaction: discord.Interaction, values: list[str]) -> None:
        await show(interaction, OfferPreviewPanel(self.services, values[0], back=self))


class OfferPreviewPanel(Panel):
    def __init__(self, services: Services, offer_id: str, *, back: OffersPanel) -> None:
        super().__init__(services)
        self.offer_id = offer_id
        self.back = back

    async def load(self, interaction: discord.Interaction) -> None:
        offers = live_offers(
            self.services.database.offers(interaction.guild_id), now=int(time.time())
        )
        offer = next((item for item in offers if item.id == self.offer_id), None)
        if offer is None:
            raise ValueError("This offer is no longer available.")
        rendered = render_offer(offer)
        self.content = f"-# Preview, nothing was posted.\n{rendered['content']}"
        self.embeds = [offer_embed(rendered)]
        self.link(**rendered["button"])
        self.button("Back", self.back._at(self.back.page))


def _offer_line(offer: Offer) -> str:
    kind = "🎟️" if offer.voucher_code else "🏷️"
    ends = f", ends <t:{offer.ends_at}:R>" if offer.ends_at else ""
    name = clean(offer.advertiser_name or offer.advertiser_id, 30)
    return f"{kind} **{clean(offer.title, 70)}** · {name}{ends}"
