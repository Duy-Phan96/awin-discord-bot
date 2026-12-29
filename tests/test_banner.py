import asyncio
import io
from types import SimpleNamespace

import aiohttp
from PIL import Image
from test_offers import row

from awin_bot.banner import DEFAULT_HUE, SIZE, BannerMaker, _brand_color, _fit, draw
from awin_bot.channels import DiscordSender
from awin_bot.offers import parse_offer
from awin_bot.posting import PostingService


def logo(color, *, size=(168, 51)):
    image = Image.new("RGB", size, "black")
    image.paste(color, (10, 10, 30, 40))
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


class Response:
    def __init__(self, status, data):
        self.status = status
        self.content = self
        self.data = data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    async def iter_chunked(self, _size):
        yield self.data


class Session:
    def __init__(self, answer):
        self.answer = answer
        self.urls = []

    def get(self, url, **_):
        self.urls.append(url)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def create(session, offer, times=1):
    maker = BannerMaker(session)

    async def run():
        return [await maker.create(offer) for _ in range(times)][-1]

    return asyncio.run(run())


def test_banner_takes_the_colour_of_the_logo_and_loads_it_once():
    session = Session(Response(200, logo((220, 10, 20))))
    banner = create(session, parse_offer(row()), times=2)

    assert Image.open(io.BytesIO(banner.png)).size == SIZE
    red, green, blue = banner.color >> 16, banner.color >> 8 & 255, banner.color & 255
    assert red > 2 * green
    assert red > 2 * blue
    assert session.urls == ["https://ui.awin.com/images/upload/merchant/profile/10.png"]


def test_logo_problems_still_give_a_banner():
    offer = parse_offer(row())
    for answer in (
        Response(404, b""),
        Response(200, b"no picture"),
        Response(200, logo((1, 2, 3), size=(4000, 1001))),
        aiohttp.ClientError(),
        TimeoutError(),
    ):
        assert create(Session(answer), offer) == draw(offer, None)


def test_black_and_white_logo_gets_the_default_colour():
    assert _brand_color(Image.new("RGBA", (20, 20), "white"))[0] == DEFAULT_HUE


def test_long_and_unusual_titles_are_drawn():
    for title in ("🎁🎁", "W" * 300, "Free delivery " * 15):
        assert draw(parse_offer(row(title=title)), None).png
    font, lines = _fit("Free delivery " * 15, 500, max_lines=2)
    assert len(lines) == 2
    assert lines[-1].endswith("…")
    assert all(font.getlength(line) <= 500 for line in lines)


def test_post_is_sent_without_a_picture_if_drawing_fails():
    class Broken:
        async def create(self, offer):
            return None

    posting = PostingService(None, None, Broken())
    rendered = asyncio.run(posting.render(parse_offer(row())))
    assert "image" not in rendered
    assert "image" not in rendered["embed"]


def test_channel_without_attach_files_gets_the_post_without_the_picture(monkeypatch):
    sent = []

    async def send(content, **values):
        sent.append(values)
        return SimpleNamespace(id=5)

    allowed = SimpleNamespace(attach_files=False)
    channel = SimpleNamespace(
        guild=SimpleNamespace(me=None), permissions_for=lambda _me: allowed, send=send
    )
    monkeypatch.setattr("awin_bot.channels.require_post_channel", lambda _guild, _id: channel)
    client = SimpleNamespace(get_guild=lambda _id: None)
    rendered = {
        "content": "Ad",
        "embed": {"description": "x", "image": {"url": "attachment://offer.png"}},
        "button": {"label": "Go", "url": "https://example.com"},
        "image": b"png",
    }
    for value in (False, True):
        allowed.attach_files = value
        asyncio.run(DiscordSender(client, 1).send(2, rendered, nonce="a"))

    assert [len(values["files"]) for values in sent] == [0, 1]
    assert [values["embed"].image.url for values in sent] == [None, "attachment://offer.png"]
