"""The picture of a post: the shop's own logo from Awin on a background in its colours."""

from __future__ import annotations

import asyncio
import colorsys
import io
import logging
from collections import OrderedDict
from dataclasses import dataclass
from importlib import resources

import aiohttp
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from .offers import Offer
from .rendering import headline

# Awin names this address as the logo of each programme.
LOGO_URL = "https://ui.awin.com/images/upload/merchant/profile/{}.png"
MAX_LOGO_BYTES = 2 * 1024 * 1024
MAX_LOGO_PIXELS = 4_000_000
LOGO_TIMEOUT_SECONDS = 8
MAX_CACHED_LOGOS = 32

SIZE = (1200, 460)
DEFAULT_HUE = 0.72
_MARGIN = 60
_LOGO_ROOM = (340, 250)
_PADDING = 30

_log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Banner:
    png: bytes
    color: int


class BannerMaker:
    """Draws banners. A missing logo or any error never stops a post."""

    def __init__(self, session: aiohttp.ClientSession) -> None:
        self._session = session
        self._logos: OrderedDict[str, bytes] = OrderedDict()

    async def create(self, offer: Offer) -> Banner | None:
        try:
            logo = await self._logo(offer.advertiser_id)
            return await asyncio.to_thread(draw, offer, logo)
        except Exception:
            _log.exception("The picture of an offer could not be drawn.")
            return None

    async def _logo(self, advertiser_id: str) -> bytes | None:
        if advertiser_id in self._logos:
            self._logos.move_to_end(advertiser_id)
            return self._logos[advertiser_id]
        if not (advertiser_id.isascii() and advertiser_id.isdigit()):
            return None
        try:
            async with self._session.get(
                LOGO_URL.format(advertiser_id),
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=LOGO_TIMEOUT_SECONDS),
            ) as response:
                if response.status != 200:
                    return None
                data = bytearray()
                async for chunk in response.content.iter_chunked(64 * 1024):
                    data += chunk
                    if len(data) > MAX_LOGO_BYTES:
                        return None
        except (aiohttp.ClientError, TimeoutError):
            _log.warning("The logo of partner %s could not be loaded.", advertiser_id)
            return None
        self._logos[advertiser_id] = bytes(data)
        if len(self._logos) > MAX_CACHED_LOGOS:
            self._logos.popitem(last=False)
        return bytes(data)


def draw(offer: Offer, logo_data: bytes | None) -> Banner:
    logo = _open_logo(logo_data)
    hue, saturation = _brand_color(logo)
    image = _background(hue, saturation)
    pen = ImageDraw.Draw(image)

    left = _MARGIN
    if logo is not None:
        left += _paste_logo(image, logo) + 50
    width = SIZE[0] - _MARGIN - left

    accent = _rgb(hue, saturation, 0.72)
    shop = _drawable(offer.advertiser_name or "")
    title = _drawable(headline(offer)) or shop
    label = "VOUCHER CODE" if offer.voucher_code else "OFFER"

    title_font, lines = _fit(title, width, max_lines=2 if shop else 3)
    line_height = round(title_font.size * 1.14)
    height = 44 + 26 + line_height * len(lines) + (78 if shop else 0)
    top = (SIZE[1] - height) // 2

    font = _font(22)
    pen.rounded_rectangle(
        (left, top, left + pen.textlength(label, font=font) + 40, top + 44), radius=22, fill=accent
    )
    pen.text((left + 20, top + 22), label, font=font, fill=(18, 18, 24), anchor="lm")
    top += 44 + 26
    if shop:
        shop_font, shop_lines = _fit(shop, width, max_lines=1, largest=60, smallest=28)
        pen.text((left, top + 30), shop_lines[0], font=shop_font, fill=accent, anchor="lm")
        top += 78
    for line in lines:
        pen.text((left, top + line_height // 2), line, font=title_font, fill="white", anchor="lm")
        top += line_height

    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    red, green, blue = _rgb(hue, saturation, 0.6)
    return Banner(buffer.getvalue(), red << 16 | green << 8 | blue)


def _open_logo(data: bytes | None) -> Image.Image | None:
    if not data:
        return None
    try:
        with Image.open(io.BytesIO(data), formats=("PNG", "JPEG", "GIF", "WEBP")) as logo:
            if logo.width * logo.height > MAX_LOGO_PIXELS or min(logo.size) < 16:
                return None
            return logo.convert("RGBA")
    except (OSError, ValueError, SyntaxError):
        return None


def _brand_color(logo: Image.Image | None) -> tuple[float, float]:
    """Return hue and saturation of the most common strong colour of the logo."""
    if logo is None:
        return DEFAULT_HUE, 0.75
    small = logo.copy()
    small.thumbnail((80, 80))
    weights = [0.0] * 24
    sums = [[0.0, 0.0] for _ in weights]
    visible = 0
    for red, green, blue, alpha in small.get_flattened_data():
        if alpha < 128:
            continue
        visible += 1
        hue, saturation, value = colorsys.rgb_to_hsv(red / 255, green / 255, blue / 255)
        if saturation < 0.35 or value < 0.25:
            continue
        index = int(hue * 24) % 24
        weights[index] += saturation * value
        sums[index][0] += hue * saturation * value
        sums[index][1] += saturation * saturation * value
    best = max(range(24), key=weights.__getitem__)
    if weights[best] < visible * 0.002 or not weights[best]:
        return DEFAULT_HUE, 0.75
    return sums[best][0] / weights[best], max(0.55, min(0.9, sums[best][1] / weights[best]))


def _rgb(hue: float, saturation: float, lightness: float) -> tuple[int, int, int]:
    red, green, blue = colorsys.hls_to_rgb(hue, lightness, saturation)
    return round(red * 255), round(green * 255), round(blue * 255)


def _background(hue: float, saturation: float) -> Image.Image:
    dark = Image.new("RGB", SIZE, _rgb(hue, saturation * 0.7, 0.13))
    light = Image.new("RGB", SIZE, _rgb(hue, saturation, 0.42))
    across = Image.linear_gradient("L").rotate(90).resize(SIZE)
    down = Image.linear_gradient("L").resize(SIZE)
    image = Image.composite(light, dark, ImageChops.multiply(across, down))

    glow = Image.new("L", SIZE, 0)
    pen = ImageDraw.Draw(glow)
    pen.ellipse((820, -260, 1380, 300), fill=120)
    pen.ellipse((-160, 220, 340, 720), fill=80)
    glow = glow.filter(ImageFilter.GaussianBlur(70))
    image.paste(Image.new("RGB", SIZE, _rgb(hue, saturation, 0.5)), mask=glow)

    stripes = Image.new("L", SIZE, 0)
    pen = ImageDraw.Draw(stripes)
    for offset in range(3):
        start = 960 + offset * 90
        pen.polygon(
            [(start, SIZE[1]), (start + 40, SIZE[1]), (start + 300, 0), (start + 260, 0)], fill=26
        )
    image.paste(Image.new("RGB", SIZE, "white"), mask=stripes)
    return image


def _paste_logo(image: Image.Image, logo: Image.Image) -> int:
    """Place the logo unchanged, only scaled, and return the width of its card.

    Partners do not allow edited logos. The card continues the logo's own background.
    """
    scale = min(_LOGO_ROOM[0] / logo.width, _LOGO_ROOM[1] / logo.height)
    size = max(1, round(logo.width * scale)), max(1, round(logo.height * scale))
    card = size[0] + 2 * _PADDING, size[1] + 2 * _PADDING
    top = (SIZE[1] - card[1]) // 2
    corner = logo.getpixel((0, 0))
    fill = corner[:3] if corner[3] == 255 else (255, 255, 255)
    ImageDraw.Draw(image).rounded_rectangle(
        (_MARGIN, top, _MARGIN + card[0], top + card[1]), radius=32, fill=fill
    )
    scaled = logo.resize(size, Image.Resampling.LANCZOS)
    image.paste(scaled, (_MARGIN + _PADDING, top + _PADDING), mask=scaled)
    return card[0]


def _font(size: int) -> ImageFont.FreeTypeFont:
    data = resources.files(__package__).joinpath("fonts/Montserrat-ExtraBold.ttf").read_bytes()
    return ImageFont.truetype(io.BytesIO(data), size)


def _drawable(text: str) -> str:
    """Leave out characters that the font lacks, such as emoji. The post still shows them."""
    kept = "".join(char for char in text if char < "\u0250" or char in "–—‘’“”„•…€™")
    return " ".join(kept.split())


def _fit(
    text: str, width: int, *, max_lines: int, largest: int = 92, smallest: int = 36
) -> tuple[ImageFont.FreeTypeFont, list[str]]:
    for size in range(largest, smallest - 1, -4):
        font = _font(size)
        lines = _wrap(text, font, width)
        if len(lines) <= max_lines and all(font.getlength(line) <= width for line in lines):
            return font, lines
    lines = lines[:max_lines]
    last = lines[-1]
    while last and font.getlength(last + "…") > width:
        last = last[:-1].rstrip()
    lines[-1] = last + "…"
    return font, lines


def _wrap(text: str, font: ImageFont.FreeTypeFont, width: int) -> list[str]:
    lines = [""]
    for word in text.split(" "):
        longer = f"{lines[-1]} {word}".strip()
        if lines[-1] and font.getlength(longer) > width:
            lines.append(word)
        else:
            lines[-1] = longer
    return lines
