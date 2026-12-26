"""The image being drawn, in units that don't depend on the panel's size.

`Metrics` measures, `Canvas` also draws. Text and shapes are drawn oversized,
scaled down, then mapped to the panel's 4 grays.
"""

from __future__ import annotations

from functools import cache, lru_cache
import json
from pathlib import Path
import re
import struct
import zlib

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .pen import BLACK, WHITE, Pen

FONTS = Path(__file__).parent / "fonts"
ELLIPSIS = "…"


@lru_cache(maxsize=256)
def _font(name: str, size: float) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONTS / name, size, layout_engine=ImageFont.Layout.BASIC)


@cache
def _icons() -> dict[str, str]:
    codes = json.loads((FONTS / "mdi.json").read_text())
    return {name: chr(int(code, 16)) for name, code in codes.items()}


@cache
def _missing_glyph() -> bytes:
    return bytes(_font("Roboto-Regular.ttf", 20).getmask("\U0010ffff"))


@lru_cache(maxsize=4096)
def _has_glyph(character: str) -> bool:
    if character.isspace():
        return True
    return bytes(_font("Roboto-Regular.ttf", 20).getmask(character)) != _missing_glyph()


def readable(text: str) -> str:
    """Drop words made only of missing characters, such as a lone emoji."""
    words = text.split()
    kept = [word for word in words if any(_has_glyph(c) for c in word)]
    return " ".join(kept or words)


@lru_cache(maxsize=2048)
def printable(text: str) -> str:
    """Drop emoji and other characters the font lacks, unless nothing is left."""
    kept = "".join(c for c in text if _has_glyph(c))
    if not kept.strip():
        return text
    # A dropped emoji leaves its space behind.
    return re.sub(r"\s+", " ", kept if kept == text else kept.strip())


class Metrics:
    """Text measures at a given scale (device pixels per unit)."""

    def __init__(self, scale: float, oversampling: int) -> None:
        self.scale = scale
        self.oversampling = oversampling
        self.k = scale * oversampling
        self.shortened = False

    def font(self, size: float, bold: bool = False) -> ImageFont.FreeTypeFont:
        name = "Roboto-Bold.ttf" if bold else "Roboto-Regular.ttf"
        return _font(name, round(size * self.k, 1))

    def text_width(self, text: str, size: float, bold: bool = False) -> float:
        return self.font(size, bold).getlength(printable(text)) / self.k

    def fit(self, text: str, size: float, bold: bool, width: float) -> str:
        """Shorten the text with an ellipsis so it fits."""
        text = printable(text)
        if self.text_width(text, size, bold) <= width:
            return text
        self.shortened = True
        low, high = 0, len(text)
        while low < high:
            middle = (low + high + 1) // 2
            shorter = text[:middle].rstrip() + ELLIPSIS
            if self.font(size, bold).getlength(shorter) / self.k <= width:
                low = middle
            else:
                high = middle - 1
        return text[:low].rstrip() + ELLIPSIS if low else ""


class Canvas(Metrics):
    """Draws in units. Straight edges snap to whole device pixels."""

    def __init__(
        self, width: int, height: int, scale: float, oversampling: int, *, dither: bool = True
    ) -> None:
        super().__init__(scale, oversampling)
        self.width = width / scale
        self.height = height / scale
        self.dither = dither
        self.hidden = 0  # Cards that didn't fit.
        self.image = Image.new("L", (width * oversampling, height * oversampling), WHITE)
        self.draw = ImageDraw.Draw(self.image)
        self.pen = Pen(self.draw, self.k)

    def snap(self, value: float) -> int:
        return round(value * self.scale) * self.oversampling

    def thickness(self, value: float) -> int:
        return max(1, round(value * self.scale)) * self.oversampling

    def rect(self, x: float, y: float, width: float, height: float, fill: int) -> None:
        box = (self.snap(x), self.snap(y), self.snap(x + width) - 1, self.snap(y + height) - 1)
        if box[2] >= box[0] and box[3] >= box[1]:
            self.draw.rectangle(box, fill=fill)

    def hline(self, x: float, y: float, width: float, fill: int, weight: float = 1) -> None:
        top = self.snap(y)
        self.draw.rectangle(
            (self.snap(x), top, self.snap(x + width) - 1, top + self.thickness(weight) - 1),
            fill=fill,
        )

    def vline(self, x: float, y: float, height: float, fill: int, weight: float = 1) -> None:
        left = self.snap(x)
        self.draw.rectangle(
            (left, self.snap(y), left + self.thickness(weight) - 1, self.snap(y + height) - 1),
            fill=fill,
        )

    def frame(
        self,
        x: float,
        y: float,
        width: float,
        height: float,
        *,
        radius: float = 8,
        weight: float = 1.5,
        outline: int = BLACK,
        fill: int = WHITE,
    ) -> None:
        box = (self.snap(x), self.snap(y), self.snap(x + width) - 1, self.snap(y + height) - 1)
        if box[2] > box[0] and box[3] > box[1]:
            limit = min(box[2] - box[0], box[3] - box[1]) / 2
            self.draw.rounded_rectangle(
                box,
                radius=min(radius * self.k, limit),
                fill=fill,
                outline=outline,
                width=self.thickness(weight),
            )

    def text(
        self,
        x: float,
        y: float,
        text: str,
        size: float,
        *,
        bold: bool = False,
        anchor: str = "l",
        color: int = BLACK,
        width: float | None = None,
    ) -> float:
        """Write on the baseline `y`, shortened to `width`. Returns the width used."""
        text = printable(text) if width is None else self.fit(text, size, bold, width)
        font = self.font(size, bold)
        self.draw.text((x * self.k, y * self.k), text, font=font, fill=color, anchor=f"{anchor}s")
        return font.getlength(text) / self.k

    def icon(self, name: str | None, x: float, y: float, size: float, color: int = BLACK) -> None:
        """Draw a Material Design icon in the square whose top left is (x, y)."""
        icons = _icons()
        glyph = icons.get((name or "").removeprefix("mdi:")) or icons["help-circle-outline"]
        font = _font("mdi.ttf", round(size * self.k, 1))
        # The icon fills the font's em square, which starts 1/8 below the baseline.
        self.draw.text(
            (x * self.k, (y + size * 0.875) * self.k), glyph, font=font, fill=color, anchor="ls"
        )

    def picture(
        self, image: Image.Image, x: float, y: float, width: float, height: float, *, cover: bool
    ) -> None:
        """Place a photo, dithered to the 4 grays."""
        left, top = round(x * self.scale), round(y * self.scale)
        size = (round((x + width) * self.scale) - left, round((y + height) * self.scale) - top)
        if min(size) <= 0:
            return
        if cover:
            fitted = ImageOps.fit(image, size, Image.Resampling.LANCZOS)
        else:
            fitted = ImageOps.pad(image, size, Image.Resampling.LANCZOS, color=WHITE)
        if self.dither:
            palette = Image.new("P", (1, 1))
            palette.putpalette([v for gray in (0, 85, 170, 255) for v in (gray,) * 3])
            indexed = fitted.convert("RGB").quantize(
                palette=palette, dither=Image.Dither.FLOYDSTEINBERG
            )
            fitted = indexed.convert("L")
        else:
            fitted = _nearest_gray(fitted)
        big = fitted.resize(
            (size[0] * self.oversampling, size[1] * self.oversampling), Image.Resampling.NEAREST
        )
        self.image.paste(big, (left * self.oversampling, top * self.oversampling))

    def finish(self) -> Image.Image:
        """Scale down and keep the nearest of the 4 grays."""
        return _nearest_gray(self.image.reduce(self.oversampling))


def _nearest_gray(image: Image.Image) -> Image.Image:
    return image.point([(v + 42) // 85 * 85 for v in range(256)])


def encode_png(image: Image.Image) -> bytes:
    """Write a 2-bit grayscale PNG, which Pillow can't do without a palette."""
    width, height = image.size
    pixels = image.point([v // 85 for v in range(256)])
    if width % 4:
        padded = Image.new("L", (width + 4 - width % 4, height))
        padded.paste(pixels)
        pixels = padded
    data = pixels.tobytes()
    packed = bytes(
        a << 6 | b << 4 | c << 2 | d
        for a, b, c, d in zip(data[0::4], data[1::4], data[2::4], data[3::4], strict=True)
    )
    stride = (width + 3) // 4
    rows = b"".join(
        b"\0" + packed[start : start + stride] for start in range(0, len(packed), stride)
    )

    def chunk(kind: bytes, body: bytes) -> bytes:
        checksum = zlib.crc32(kind + body)
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", checksum)

    header = struct.pack(">IIBBBBB", width, height, 2, 0, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows, 9))
        + chunk(b"IEND", b"")
    )
