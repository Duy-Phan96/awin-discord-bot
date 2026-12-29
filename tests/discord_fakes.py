"""Stand-ins for the parts of Discord that the menus use."""

from types import SimpleNamespace

import discord

from awin_bot.panels import open_panel

GUILD = 1


class Interaction:
    """One click. Discord accepts a single first answer and then only edits."""

    def __init__(self, user):
        self._user = user
        self._done = False
        self.guild_id = GUILD
        self.guild = user.guild
        self.channel_id = user.channel_id
        self.permissions = discord.Permissions(manage_guild=user.manager)
        self.response = SimpleNamespace(
            is_done=lambda: self._done,
            defer=self._defer,
            send_message=self._answer,
            send_modal=self._modal,
        )
        self.followup = SimpleNamespace(send=self._send)

    def _acknowledge(self):
        assert not self._done, "Discord accepts only one first answer."
        self._done = True

    async def _defer(self, **kwargs):
        self._acknowledge()

    async def _answer(self, text, **kwargs):
        self._acknowledge()
        await self._send(text, **kwargs)

    async def _send(self, text=None, *, ephemeral, file=None):
        assert ephemeral
        self._user.notices.append(text)
        self._user.files.append(file)

    async def _modal(self, modal):
        self._acknowledge()
        modal.to_dict()
        self._user.modal = modal

    async def edit_original_response(self, *, content, embeds, attachments, view):
        assert self._done
        assert 0 < len(content) < 2000
        for row in view.to_components():
            assert len(row["components"]) <= 5
        self._user.panel = view


class User:
    """Opens /awin and presses buttons by their label."""

    def __init__(self, services, *, guild=None, channel_id=5):
        self.services = services
        self.guild = guild
        self.channel_id = channel_id
        self.manager = True
        self.panel = None
        self.modal = None
        self.notices = []
        self.files = []

    async def open(self, panel):
        await open_panel(Interaction(self), panel)

    @property
    def text(self):
        return self.panel.content

    def item(self, label):
        for item in self.panel.children:
            if label in (getattr(item, "label", None), getattr(item, "placeholder", None)):
                return item
        raise AssertionError(f"{label!r} is not shown.")

    def shows(self, label):
        return any(getattr(item, "label", None) == label for item in self.panel.children)

    async def _run(self, view, callback, item):
        interaction = Interaction(self)
        if not await view.interaction_check(interaction):
            return
        try:
            await callback(interaction)
        except Exception as error:
            if item is None:
                await view.on_error(interaction, error)
            else:
                await view.on_error(interaction, error, item)
        assert interaction._done, "Discord would report a failed interaction."

    async def press(self, label):
        item = self.item(label)
        assert not item.disabled, f"{label!r} is disabled."
        await self._run(self.panel, item.callback, item)

    async def choose(self, placeholder, *values):
        item = self.item(placeholder)
        assert set(values) <= {option.value for option in item.options}
        item._values = list(values)
        await self._run(self.panel, item.callback, item)

    async def submit(self, **values):
        """Send the open form. File fields take a fake attachment."""
        for name, value in values.items():
            field = getattr(self.modal, name)
            if isinstance(field, discord.ui.Label):
                field.component._values = [value]
            else:
                field._value = value
        await self._run(self.modal, self.modal.on_submit, None)


class Attachment:
    def __init__(self, data):
        self._data = data
        self.size = len(data)

    async def read(self):
        return self._data


class Guild:
    """Text channels with a set of channels the bot may post in."""

    def __init__(self, names, *, locked=(), may_create=False):
        permissions = discord.Permissions(manage_channels=may_create)
        self.me = SimpleNamespace(guild_permissions=permissions)
        self.channels = {}
        for number, name in enumerate(names, start=1):
            channel = TextChannel(number, name, self, locked=name in locked)
            self.channels[number] = channel

    def by_category(self):
        return [(None, list(self.channels.values()))]

    @property
    def text_channels(self):
        return list(self.channels.values())

    async def create_text_channel(self, name):
        channel = TextChannel(len(self.channels) + 1, name, self, locked=False)
        self.channels[channel.id] = channel
        return channel

    def get_channel(self, channel_id):
        return self.channels.get(channel_id)


class TextChannel(discord.TextChannel):
    __slots__ = ("locked",)

    def __init__(self, channel_id, name, guild, *, locked):
        self.id = channel_id
        self.name = name
        self.guild = guild
        self.category_id = None
        self.locked = locked

    @property
    def category(self):
        return None

    def permissions_for(self, member):
        return discord.Permissions(
            view_channel=True, send_messages=not self.locked, embed_links=not self.locked
        )


def headline_of(panel):
    """The benefit line of the previewed post."""
    return panel.embeds[0].description.split("\n")[1].removeprefix("## ")
