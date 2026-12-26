"""What cards look like. Plain data in, no Home Assistant imports.

A widget knows the least height it needs at a given width, and draws itself in
whatever height it gets. Units are pixels on an 800x480 panel at scale 1.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import math

from PIL import Image, ImageDraw

from .canvas import Canvas, Metrics, readable
from .pen import BLACK, DARK, LIGHT, WHITE, Pen
from .weather_icons import draw_weather

GAP = 8
PAD = 12


class Widget:
    """Base class. `stretch` is the share of spare height the widget wants."""

    stretch: float = 0

    def height(self, m: Metrics, width: float) -> float:
        raise NotImplementedError

    def most(self, width: float) -> float:
        """The height above which more doesn't help."""
        return math.inf

    def paint(self, c: Canvas, x: float, y: float, width: float, height: float) -> None:
        raise NotImplementedError

    def count(self) -> int:
        """How many cards this is, to tell how many didn't fit."""
        return 1


# Containers


@dataclass
class Stack(Widget):
    """Widgets below each other. Leaves out those that don't fit."""

    children: list[Widget]
    gap: float = GAP

    @property
    def stretch(self) -> float:
        return max((child.stretch for child in self.children), default=0)

    def height(self, m: Metrics, width: float) -> float:
        heights = [child.height(m, width) for child in self.children]
        return sum(heights) + self.gap * max(0, len(heights) - 1)

    def paint(self, c: Canvas, x: float, y: float, width: float, height: float) -> None:
        heights = [child.height(c, width) for child in self.children]
        spare = height - sum(heights) - self.gap * max(0, len(heights) - 1)
        wanted = sum(child.stretch for child in self.children)
        bottom = y + height + 0.5
        for child, least in zip(self.children, heights, strict=True):
            tall = least
            if spare > 0 and wanted:
                tall = max(least, min(tall + spare * child.stretch / wanted, child.most(width)))
            if y + tall > bottom:
                # A container, or a card that can do with less, still shows something.
                room = bottom - y
                if isinstance(child, Stack | Beside) and room > 40:
                    child.paint(c, x, y, width, room)
                else:
                    c.hidden += child.count()
                y = bottom
                continue
            child.paint(c, x, y, width, tall)
            y += tall + self.gap

    def count(self) -> int:
        return sum(child.count() for child in self.children)


@dataclass
class Beside(Widget):
    """Widgets next to each other, on a grid of `total` columns."""

    children: list[tuple[Widget, float]]
    total: float = 0
    gap: float = GAP

    @property
    def stretch(self) -> float:
        return max((child.stretch for child, _ in self.children), default=0)

    def _columns(self, x: float, width: float) -> list[tuple[Widget, float, float]]:
        total = self.total or sum(span for _, span in self.children)
        unit = (width + self.gap) / total
        columns = []
        for child, span in self.children:
            columns.append((child, x, span * unit - self.gap))
            x += span * unit
        return columns

    def height(self, m: Metrics, width: float) -> float:
        return max((child.height(m, w) for child, _, w in self._columns(0, width)), default=0)

    def paint(self, c: Canvas, x: float, y: float, width: float, height: float) -> None:
        for child, left, wide in self._columns(x, width):
            child.paint(c, left, y, wide, height)

    def count(self) -> int:
        return sum(child.count() for child, _ in self.children)


@dataclass
class Box(Widget):
    """A card: border, optional title, content."""

    child: Widget
    title: str = ""
    icon: str | None = None

    @property
    def stretch(self) -> float:
        return self.child.stretch

    def _top(self) -> float:
        return 36 if self.title else PAD - 2

    def height(self, m: Metrics, width: float) -> float:
        return self._top() + self.child.height(m, width - 2 * PAD) + PAD - 2

    def paint(self, c: Canvas, x: float, y: float, width: float, height: float) -> None:
        c.frame(x, y, width, height)
        if self.title:
            left = x + PAD
            if self.icon:
                c.icon(self.icon, left, y + 9, 22)
                left += 28
            c.text(left, y + 26, self.title, 18, bold=True, width=x + width - PAD - left)
        top = self._top()
        self.child.paint(c, x + PAD, y + top, width - 2 * PAD, height - top - PAD + 2)


# Cards


@dataclass
class Row:
    """One line of a list. `kind` is row, section or divider."""

    name: str = ""
    value: str = ""
    icon: str | None = None
    secondary: str = ""
    active: bool = False
    kind: str = "row"
    level: float | None = None  # Draws a bar, 0 to 1.


@dataclass
class Rows(Widget):
    """A list, as in the entities card."""

    rows: list[Row]
    ROW = 34
    ROOMY = 52

    def _least(self, row: Row) -> float:
        if row.kind == "divider":
            return 11
        if row.kind == "section":
            return 30
        return self.ROW + (12 if row.secondary else 0) + (8 if row.level is not None else 0)

    @property
    def stretch(self) -> float:
        return 0.01  # Only when nothing else wants the space.

    def height(self, m: Metrics, width: float) -> float:
        return sum(self._least(row) for row in self.rows)

    def paint(self, c: Canvas, x: float, y: float, width: float, height: float) -> None:
        plain = sum(row.kind == "row" for row in self.rows) or 1
        spare = max(0, height - self.height(c, width)) / plain
        extra = min(spare, self.ROOMY - self.ROW)
        size = 17 if extra < 6 else 19
        with_icons = any(row.icon for row in self.rows)
        for row in self.rows:
            tall = self._least(row)
            if row.kind == "divider":
                c.hline(x, y + tall / 2, width, LIGHT)
            elif row.kind == "section":
                c.text(x, y + 21, row.name, 15, bold=True, width=width)
                c.hline(x, y + 27, width, LIGHT)
            else:
                tall += extra
                self._paint_row(c, row, x, y, width, tall, size, with_icons)
            y += tall

    def _paint_row(
        self,
        c: Canvas,
        row: Row,
        x: float,
        y: float,
        width: float,
        tall: float,
        size: float,
        with_icons: bool,
    ) -> None:
        right = x + width
        left = x
        if with_icons:
            if row.icon:
                c.icon(row.icon, x, y + tall / 2 - 12, 24)
            left += 34
        middle = y + tall / 2 + size * 0.35
        if row.secondary:
            middle -= 8
        if row.level is not None:
            middle -= 5
            c.frame(left, middle + 7, right - left, 9, radius=4, weight=1)
            level = min(max(row.level, 0), 1) * (right - left)
            if level > 3:
                c.frame(left, middle + 7, level, 9, radius=4, weight=1, fill=BLACK)
        if row.value:
            room = (right - left) * (0.62 if row.name else 1)
            used = c.text(right, middle, row.value, size, bold=True, anchor="r", width=room)
            right -= used + 10
        c.text(left, middle, row.name, size, width=right - left)
        if row.secondary:
            c.text(left, middle + 17, row.secondary, 13, color=DARK, width=x + width - left)


@dataclass
class Tile(Widget):
    """Icon, name and state in a small card."""

    name: str
    state: str = ""
    icon: str | None = None
    active: bool = False
    vertical: bool = False

    def height(self, m: Metrics, width: float) -> float:
        return 92 if self.vertical else 56

    def paint(self, c: Canvas, x: float, y: float, width: float, height: float) -> None:
        c.frame(x, y, width, height)
        if self.vertical:
            top = y + (height - 92) / 2 + 9
            middle = x + width / 2
            self._paint_icon(c, middle - 18, top)
            line = top + (52 if self.state else 60)
            c.text(middle, line, self.name, 15, anchor="m", width=width - 12)
            if self.state:
                c.text(middle, line + 18, self.state, 16, bold=True, anchor="m", width=width - 12)
            return
        middle = y + height / 2
        self._paint_icon(c, x + 9, middle - 18)
        left, room = x + 54, width - 62
        if self.state:
            c.text(left, middle - 4, self.name, 15, width=room)
            c.text(left, middle + 16, self.state, 18, bold=True, width=room)
        else:
            c.text(left, middle + 6, self.name, 17, bold=True, width=room)

    def _paint_icon(self, c: Canvas, x: float, y: float) -> None:
        """Black when active, so a glance is enough."""
        if self.active:
            c.pen.circle(x + 18, y + 18, 18, BLACK)
        c.icon(self.icon, x + 6, y + 6, 24, WHITE if self.active else BLACK)


@dataclass
class Series:
    """A line. Points are (time, value) with None where data is missing."""

    points: list[tuple[float, float | None]]
    name: str = ""
    step: bool = False
    value: str = ""


@dataclass
class BigValue(Widget):
    """One number you can read from across the room."""

    name: str
    value: str
    unit: str = ""
    icon: str | None = None
    note: str = ""
    line: list[tuple[float, float | None]] = field(default_factory=list)

    @property
    def stretch(self) -> float:
        return 0.5 if self.line else 0

    def height(self, m: Metrics, width: float) -> float:
        return 84 + (18 if self.note else 0) + (36 if self.line else 0)

    def paint(self, c: Canvas, x: float, y: float, width: float, height: float) -> None:
        c.frame(x, y, width, height)
        left, room = x + PAD, width - 2 * PAD
        if self.icon:
            c.icon(self.icon, x + width - PAD - 24, y + 9, 24)
            room -= 30
        c.text(left, y + 27, self.name, 16, width=room)
        room = width - 2 * PAD
        unit = c.text_width(self.unit, 18) + 4 if self.unit else 0
        size = 40
        while size > 18 and c.text_width(self.value, size, True) + unit > room:
            size -= 2
        used = c.text(left, y + 70, self.value, size, bold=True, width=room - unit)
        if self.unit:
            c.text(left + used + 4, y + 70, self.unit, 18)
        bottom = y + 74
        if self.note:
            c.text(left, y + 91, self.note, 14, width=room)
            bottom += 20
        if self.line:
            _paint_spark(c, self.line, left, bottom + 6, room, y + height - PAD - bottom - 6)


def _paint_spark(
    c: Canvas,
    points: list[tuple[float, float | None]],
    x: float,
    y: float,
    width: float,
    height: float,
) -> None:
    known = [(t, v) for t, v in points if v is not None]
    if len(known) < 2 or height < 8:
        return
    low, high = min(v for _, v in known), max(v for _, v in known)
    start, end = known[0][0], known[-1][0]
    span, time = (high - low) or 1, (end - start) or 1
    line = [
        (x + (t - start) / time * width, y + height - 2 - (v - low) / span * (height - 4))
        for t, v in known
    ]
    c.pen.polygon([(x, y + height), *line, (x + width, y + height)], LIGHT)
    c.pen.polyline(line, 2.5, BLACK)


@dataclass
class Gauge(Widget):
    """Half circle, filled up to the value."""

    name: str
    text: str
    fraction: float
    marks: list[float] = field(default_factory=list)

    def height(self, m: Metrics, width: float) -> float:
        return min(width * 0.5, 84) + 50

    def paint(self, c: Canvas, x: float, y: float, width: float, height: float) -> None:
        c.frame(x, y, width, height)
        radius = min((width - 28) / 2, height - 48)
        cx, cy = x + width / 2, y + (height - radius - 32) / 2 + radius + 2
        ring = radius * 0.24

        def arc(start: float, end: float, color: int) -> None:
            steps = max(2, int((end - start) * 60))
            angles = [math.pi * (1 - start - (end - start) * i / steps) for i in range(steps + 1)]
            outer = [(cx + radius * math.cos(a), cy - radius * math.sin(a)) for a in angles]
            inner = [
                (cx + (radius - ring) * math.cos(a), cy - (radius - ring) * math.sin(a))
                for a in reversed(angles)
            ]
            c.pen.polygon(outer + inner, color)

        arc(0, 1, LIGHT)
        fraction = min(max(self.fraction, 0), 1)
        if fraction > 0.005:
            arc(0, fraction, BLACK)
        for mark in self.marks:
            if 0 < mark < 1:
                angle = math.pi * (1 - mark)
                along, up = math.cos(angle), -math.sin(angle)
                c.pen.polyline(
                    [
                        (cx + (radius - ring - 1) * along, cy + (radius - ring - 1) * up),
                        (cx + (radius + 1) * along, cy + (radius + 1) * up),
                    ],
                    2.5,
                    WHITE,
                )
        room = (radius - ring) * 1.75
        size = 30
        while size > 14 and c.text_width(self.text, size, True) > room:
            size -= 1
        c.text(cx, cy - 1, self.text, size, bold=True, anchor="m", width=room)
        c.text(cx, cy + 22, self.name, 16, anchor="m", width=width - 2 * PAD)


@dataclass
class Heading(Widget):
    text: str
    icon: str | None = None
    small: bool = False
    badges: list[tuple[str | None, str]] = field(default_factory=list)

    def height(self, m: Metrics, width: float) -> float:
        return 26 if self.small else 30

    def count(self) -> int:
        return 0

    def paint(self, c: Canvas, x: float, y: float, width: float, height: float) -> None:
        base = y + height - 7
        right = x + width - 2
        for icon, text in reversed(self.badges):
            right -= c.text(right, base, text, 15, bold=True, anchor="r", width=width / 2)
            if icon:
                right -= 21
                c.icon(icon, right, base - 14, 18)
            right -= 10
        size = 16 if self.small else 20
        left = x + 2
        if self.icon:
            c.icon(self.icon, left, base - size, size + 4)
            left += size + 10
        c.text(left, base, self.text, size, bold=True, width=max(0, right - left))


@dataclass
class Badges(Widget):
    """The view's badges: (icon, text, active)."""

    items: list[tuple[str | None, str, bool]]

    def height(self, m: Metrics, width: float) -> float:
        return 32

    def count(self) -> int:
        return 0

    def paint(self, c: Canvas, x: float, y: float, width: float, height: float) -> None:
        left = x
        for icon, text, active in self.items:
            wide = 20 + (24 if icon else 0) + min(c.text_width(text, 16, True), 200)
            if left + wide > x + width:
                break
            c.frame(left, y, wide, 32, radius=16, fill=BLACK if active else WHITE)
            color = WHITE if active else BLACK
            start = left + 10
            if icon:
                c.icon(icon, start - 1, y + 6, 20, color)
                start += 24
            c.text(start, y + 22, text, 16, bold=True, color=color, width=200)
            left += wide + GAP


@dataclass
class Glance(Widget):
    """A grid of (icon, name, state, active)."""

    cells: list[tuple[str | None, str, str, bool]]
    columns: int = 5

    def _layout(self, width: float) -> tuple[int, float]:
        columns = max(1, min(self.columns, len(self.cells), int(width // 62) or 1))
        any_name = any(name for _, name, _, _ in self.cells)
        any_state = any(state for _, _, state, _ in self.cells)
        return columns, 32 + 18 * any_name + 20 * any_state + 6

    def height(self, m: Metrics, width: float) -> float:
        columns, tall = self._layout(width)
        return math.ceil(len(self.cells) / columns) * tall

    def paint(self, c: Canvas, x: float, y: float, width: float, height: float) -> None:
        columns, tall = self._layout(width)
        wide = width / columns
        for index, (icon, name, state, active) in enumerate(self.cells):
            middle = x + (index % columns + 0.5) * wide
            line = y + index // columns * tall
            if name:
                c.text(middle, line + 14, name, 14, anchor="m", width=wide - 6)
                line += 18
            if active:
                c.pen.circle(middle, line + 15, 15, BLACK)
            c.icon(icon, middle - 11, line + 4, 22, WHITE if active else BLACK)
            if state:
                c.text(middle, line + 46, state, 15, bold=True, anchor="m", width=wide - 6)


@dataclass
class Message(Widget):
    """For cards that can't be drawn."""

    text: str
    icon: str = "mdi:eye-off-outline"

    def height(self, m: Metrics, width: float) -> float:
        return 44

    def paint(self, c: Canvas, x: float, y: float, width: float, height: float) -> None:
        c.frame(x, y, width, height, outline=LIGHT)
        c.icon(self.icon, x + PAD, y + height / 2 - 11, 22, DARK)
        c.text(x + PAD + 32, y + height / 2 + 5, self.text, 15, color=DARK, width=width - 56)


@dataclass
class Centered(Widget):
    """A clock or a date."""

    lines: list[tuple[str, float, bool]]

    def height(self, m: Metrics, width: float) -> float:
        return sum(size * 1.2 for _, size, _ in self.lines) + 2 * PAD

    def paint(self, c: Canvas, x: float, y: float, width: float, height: float) -> None:
        c.frame(x, y, width, height)
        top = y + (height - self.height(c, width)) / 2 + PAD
        for text, size, bold in self.lines:
            fitting = size
            while fitting > 12 and c.text_width(text, fitting, bold) > width - 2 * PAD:
                fitting -= 1
            c.text(
                x + width / 2,
                top + size * 0.95,
                text,
                fitting,
                bold=bold,
                anchor="m",
                width=width - 2 * PAD,
            )
            top += size * 1.2


@dataclass
class Picture(Widget):
    """A photo or camera, with an optional caption and labels placed on it."""

    image: Image.Image
    caption: str = ""
    value: str = ""
    cover: bool = True
    # (x, y, icon, text), positions from 0 to 1.
    labels: list[tuple[float, float, str | None, str]] = field(default_factory=list)
    stretch: float = 1

    def height(self, m: Metrics, width: float) -> float:
        return min(self.most(width), width * 0.5, 220)

    def most(self, width: float) -> float:
        return width * self.image.height / self.image.width

    def paint(self, c: Canvas, x: float, y: float, width: float, height: float) -> None:
        c.picture(self.image, x, y, width, height, cover=self.cover)
        for px, py, icon, text in self.labels:
            wide = (22 if icon else 0) + (c.text_width(text, 15, True) if text else 0) + 8
            left = min(max(x + px * width - wide / 2, x + 2), x + width - wide - 2)
            top = min(max(y + py * height - 12, y + 2), y + height - 26)
            c.frame(left, top, wide, 24, radius=6, weight=1)
            if icon:
                c.icon(icon, left + 3, top + 2, 20)
            if text:
                c.text(left + (26 if icon else 4), top + 18, text, 15, bold=True)
        if self.caption or self.value:
            c.rect(x, y + height - 32, width, 32, BLACK)
            base, right = y + height - 10, x + width - PAD
            if self.value:
                right -= 10 + c.text(
                    right, base, self.value, 17, bold=True, anchor="r", color=WHITE, width=width / 2
                )
            c.text(x + PAD, base, self.caption, 17, color=WHITE, width=right - x - PAD)


# Text


@dataclass
class Block:
    """A paragraph of (text, bold) spans."""

    spans: list[tuple[str, bool]]
    size: float = 17
    bullet: str = ""
    indent: int = 0
    rule: bool = False
    table: list[tuple[list[str], bool]] = field(default_factory=list)  # (cells, bold)


@dataclass
class Text(Widget):
    """Wrapped text, from the markdown card."""

    blocks: list[Block]

    @staticmethod
    def _inset(m: Metrics, block: Block) -> float:
        if not block.bullet:
            return block.indent * 18
        return block.indent * 18 + max(18, m.text_width(block.bullet, block.size) + 8)

    def _wrap(self, m: Metrics, block: Block, width: float) -> list[list[tuple[str, bool]]]:
        space = m.text_width("a a", block.size) - m.text_width("aa", block.size)
        lines: list[list[tuple[str, bool]]] = [[]]
        used = 0.0
        for text, bold in block.spans:
            for number, part in enumerate(text.split("\n")):
                if number:
                    lines.append([])
                    used = 0
                for word in readable(part).split():
                    wide = m.text_width(word, block.size, bold)
                    if lines[-1] and used + space + wide > width:
                        lines.append([])
                        used = 0
                    used += wide + (space if lines[-1] else 0)
                    lines[-1].append((word, bold))
        return lines

    def height(self, m: Metrics, width: float) -> float:
        total = 0.0
        for block in self.blocks:
            if block.rule:
                total += 12
                continue
            if block.table:
                total += len(block.table) * 24 + 6
                continue
            lines = self._wrap(m, block, width - self._inset(m, block))
            total += len(lines) * block.size * 1.3
            total += 2 if block.bullet else 5
        return total

    def paint(self, c: Canvas, x: float, y: float, width: float, height: float) -> None:
        bottom = y + height + 1
        for block in self.blocks:
            if block.rule:
                c.hline(x, y + 5, width, LIGHT)
                y += 12
                continue
            if block.table:
                y = self._paint_table(c, block.table, x, y, width, bottom)
                continue
            inset = self._inset(c, block)
            if block.bullet:
                c.text(x + block.indent * 18 + 2, y + block.size, block.bullet, block.size)
            space = c.text_width("a a", block.size) - c.text_width("aa", block.size)
            for line in self._wrap(c, block, width - inset):
                if y + block.size * 1.3 > bottom:
                    return
                left = x + inset
                for word, bold in line:
                    room = x + width - left
                    left += c.text(left, y + block.size, word, block.size, bold=bold, width=room)
                    left += space
                y += block.size * 1.3
            y += 2 if block.bullet else 5

    @staticmethod
    def _paint_table(
        c: Canvas,
        table: list[tuple[list[str], bool]],
        x: float,
        y: float,
        width: float,
        bottom: float,
    ) -> float:
        widths = [0.0] * max(len(cells) for cells, _ in table)
        for cells, bold in table:
            for index, cell in enumerate(cells):
                widths[index] = max(widths[index], c.text_width(cell, 16, bold) + 14)
        shrink = min(1, width / max(1, sum(widths)))
        for cells, bold in table:
            if y + 22 > bottom:
                break
            left = x
            for index, cell in enumerate(cells):
                wide = widths[index] * shrink
                c.text(left, y + 16, cell, 16, bold=bold, width=wide - 8)
                left += wide
            if bold:
                c.hline(x, y + 21, min(width, sum(widths)), LIGHT)
            y += 24
        return y + 6


# Charts

LINE_STYLES = ((BLACK, 3.0, 0), (DARK, 3.0, 9), (LIGHT, 4.0, 0), (BLACK, 2.0, 4))
WHOLE_STEPS = (1, 2, 5, 10)


@dataclass
class Bar:
    """An hour of rain or snow, or a statistic. Height goes from 0 to 1."""

    start: float
    end: float
    level: float
    kind: str = ""
    dotted: bool = False


@dataclass
class Chart(Widget):
    """Lines over time, with optional bars behind them."""

    series: list[Series]
    start: float
    end: float
    ticks: list[tuple[float, str]]
    number: Callable[[float, int], str]
    unit: str = ""
    now: float | None = None  # Marks the present, and grays out the past.
    bars: list[Bar] = field(default_factory=list)
    low: float | None = None
    high: float | None = None
    empty: str = "–"
    least: float = 130
    stretch: float = 1

    def height(self, m: Metrics, width: float) -> float:
        return self.least + self._legend_height(width)

    def _legend(self) -> list[Series]:
        return [series for series in self.series if series.name]

    def _legend_height(self, width: float) -> float:
        per_line = max(1, int(width // 170))
        return math.ceil(len(self._legend()) / per_line) * 20

    def paint(self, c: Canvas, x: float, y: float, width: float, height: float) -> None:
        self._paint_legend(c, x, y, width)
        top = self._legend_height(width)
        y, height = y + top, height - top
        values = [v for s in self.series for _, v in s.points if v is not None]
        bars_only = not values and any(bar.level > 0 for bar in self.bars)
        if not values and not bars_only and self.low is None:
            c.text(x + width / 2, y + height / 2 + 8, self.empty, 20, anchor="m", width=width)
            return
        low, high, step = self._scale(values or [0, 1], height)
        decimals = max(0, -math.floor(math.log10(step) + 1e-9)) if step < 1 else 0
        if step * 10**decimals % 1 > 1e-6:
            decimals += 1
        lines = []
        for i in range(math.ceil(low / step - 1e-9), math.floor(high / step + 1e-9) + 1):
            lines.append((i * step, f"{self.number(i * step, decimals)}{self.unit}"))
        left = x + max(c.text_width(label, 15) for _, label in lines) + 8
        right, base = x + width - 6, y + height - 24
        y += 20 if any(bar.kind for bar in self.bars) else 8

        def x_at(time: float) -> float:
            return left + (time - self.start) / (self.end - self.start) * (right - left)

        def y_at(value: float) -> float:
            return base - (value - low) / (high - low) * (base - y)

        self._paint_bars(c, x_at, x, y, base, left, right)
        for value, label in lines:
            line = y_at(value)
            if abs(value) < step / 1000 and low < 0:
                c.hline(left, line, right - left, LIGHT, 2)
            else:
                dot = left
                while dot < right:
                    c.hline(dot, line, 2, LIGHT)
                    dot += 7
            if not bars_only or self.high is not None:
                c.text(left - 8, line + 5, label, 15, anchor="r")
        c.hline(left, base - 1, right - left, BLACK, 2)
        for time, _ in self.ticks:
            c.vline(min(x_at(time), right - 2), base, 5, BLACK, 2)
        _paint_ticks(c, self.ticks, x_at, base + 20, left - 14, right + 6)
        for index, series in enumerate(self.series):
            self._paint_series(c, series, index, x_at, y_at)
        self._paint_now(c, x_at, y_at, y, base)

    def _scale(self, values: list[float], height: float) -> tuple[float, float, float]:
        low = min(values) if self.low is None else self.low
        high = max(values) if self.high is None else self.high
        if high <= low:
            low, high = low - 1, high + 1
        rough = (high - low) / max(2, min(6, (height - 40) / 38))
        power = 10 ** math.floor(math.log10(rough))
        step = next(power * s for s in WHOLE_STEPS if power * s >= rough * 0.999)
        if self.low is None:
            low = math.floor(low / step - 0.15) * step
        if self.high is None:
            high = math.ceil(high / step + 0.15) * step
        return low, high, step

    def _paint_legend(self, c: Canvas, x: float, y: float, width: float) -> None:
        legend = self._legend()
        per_line = max(1, int(width // 170))
        wide = width / min(per_line, max(1, len(legend)))
        for index, series in enumerate(legend):
            left = x + index % per_line * wide
            line = y + index // per_line * 20 + 14
            if len(self.series) > 1:
                _paint_line(c, [(left, line - 5), (left + 22, line - 5)], index)
                left += 28
            room = x + (index % per_line + 1) * wide - left - 8
            if series.value:
                used = c.text_width(series.value, 15, True)
                name = c.text(left, line, series.name, 15, width=max(20, room - used - 6))
                c.text(left + name + 6, line, series.value, 15, bold=True, width=room - name - 6)
            else:
                c.text(left, line, series.name, 15, width=room)

    def _paint_series(
        self,
        c: Canvas,
        series: Series,
        index: int,
        x_at: Callable[[float], float],
        y_at: Callable[[float], float],
    ) -> None:
        runs: list[list[tuple[float, float]]] = [[]]
        for time, value in series.points:
            if value is None:
                runs.append([])
                continue
            if series.step and runs[-1]:
                runs[-1].append((time, runs[-1][-1][1]))
            runs[-1].append((time, value))
        for run in runs:
            if self.now is not None and index == 0 and run and run[0][0] < self.now:
                value = interpolate(run, self.now)
                split = [] if value is None else [(self.now, value)]
                past = [p for p in run if p[0] < self.now] + split
                run = split + [p for p in run if p[0] > self.now]
                c.pen.polyline([(x_at(t), y_at(v)) for t, v in past], 3.5, DARK)
            line = [(x_at(t), y_at(v)) for t, v in run]
            if self.now is not None and index == 0:
                c.pen.polyline(line, 4.5, BLACK)
            else:
                _paint_line(c, line, index)

    def _paint_now(
        self,
        c: Canvas,
        x_at: Callable[[float], float],
        y_at: Callable[[float], float],
        top: float,
        base: float,
    ) -> None:
        if self.now is None or not self.series:
            return
        value = interpolate([p for p in self.series[0].points if p[1] is not None], self.now)
        if value is None:
            return
        line = top
        while line < base - 2:
            c.vline(x_at(self.now) - 1, line, min(6, base - 2 - line), BLACK, 2)
            line += 10
        c.pen.ring(x_at(self.now), y_at(value), 6.5, 3.5, BLACK, WHITE)

    def _paint_bars(
        self,
        c: Canvas,
        x_at: Callable[[float], float],
        x: float,
        top: float,
        base: float,
        left: float,
        right: float,
    ) -> None:
        runs: list[tuple[str, float, float]] = []
        most = 0.6 if any(series.points for series in self.series) else 1
        for bar in self.bars:
            if bar.end <= self.start or bar.start >= self.end:
                continue
            x0 = x_at(max(bar.start, self.start)) + 1
            x1 = x_at(min(bar.end, self.end)) - 1
            tall = min(max(bar.level, 0), 1) * (base - top) * most
            if tall:
                c.rect(x0, base - tall, x1 - x0, tall, LIGHT)
                if bar.dotted:
                    _paint_snow(c, x0, base - tall, x1 - x0, tall)
            if bar.kind and runs and runs[-1][0] == bar.kind and runs[-1][2] >= bar.start - 1:
                runs[-1] = (bar.kind, runs[-1][1], bar.end)
            elif bar.kind:
                runs.append((bar.kind, bar.start, bar.end))
        label_end = x
        for kind, start, end in runs:
            half = c.text_width(kind, 14, True) / 2
            middle = min(max((x_at(start) + x_at(end)) / 2, left + half), right - half)
            if middle - half < label_end:
                continue
            c.text(middle, top - 6, kind, 14, bold=True, anchor="m")
            label_end = middle + half + 6


def _paint_ticks(
    c: Canvas,
    ticks: list[tuple[float, str]],
    x_at: Callable[[float], float],
    y: float,
    left: float,
    right: float,
) -> None:
    """Time labels, evenly thinned out when there isn't room for all."""
    if not ticks:
        return
    widest = max(c.text_width(label, 15) for _, label in ticks)
    apart = x_at(ticks[1][0]) - x_at(ticks[0][0]) if len(ticks) > 1 else math.inf
    every = max(1, math.ceil((widest * 1.5 + 4) / apart))
    end = -math.inf
    for time, label in ticks[::every]:
        half = c.text_width(label, 15) / 2
        middle = min(max(x_at(time), left + half), right - half)
        if middle - half > end + 4:
            c.text(middle, y, label, 15, anchor="m")
            end = middle + half


def interpolate(points: list[tuple[float, float]], x: float) -> float | None:
    """The value at `x` on a line, or None outside of it."""
    for (a, p), (b, q) in zip(points, points[1:], strict=False):
        if a <= x <= b and a != b:
            return p + (q - p) * (x - a) / (b - a)
    return None


def _paint_line(c: Canvas, points: list[tuple[float, float]], index: int) -> None:
    """A line that stays distinct from its neighbors in 4 grays."""
    color, width, dash = LINE_STYLES[index % len(LINE_STYLES)]
    if not dash:
        c.pen.polyline(points, width, color)
        return
    travelled = 0.0
    for (x0, y0), (x1, y1) in zip(points, points[1:], strict=False):
        length = math.hypot(x1 - x0, y1 - y0)
        at = 0.0
        while at < length:
            phase = travelled % (dash * 1.7)
            piece = min(length - at, (dash if phase < dash else dash * 1.7) - phase + 1e-6)
            if phase < dash:
                a, b = at / length, (at + piece) / length
                c.pen.polyline(
                    [
                        (x0 + (x1 - x0) * a, y0 + (y1 - y0) * a),
                        (x0 + (x1 - x0) * b, y0 + (y1 - y0) * b),
                    ],
                    width,
                    color,
                )
            at += piece
            travelled += piece


def _paint_snow(c: Canvas, x: float, y: float, width: float, height: float) -> None:
    """White dots on a grid shared by all bars, clipped to this one."""
    box = (c.snap(x), c.snap(y), c.snap(x + width), c.snap(y + height))
    size = (box[2] - box[0], box[3] - box[1])
    if min(size) <= 0:
        return
    bar = Image.new("L", size, LIGHT)
    pen = Pen(ImageDraw.Draw(bar), c.k, -box[0], -box[1])
    for column in range(int(x // 10), int((x + width) // 10) + 1):
        for row in range(int(y // 10), int((y + height) // 10) + 1):
            pen.circle(column * 10 + 3, row * 10 + 3, 1.8, WHITE)
            pen.circle(column * 10 + 8, row * 10 + 8, 1.8, WHITE)
    c.image.paste(bar, box[:2])


@dataclass
class Segment:
    start: float
    end: float
    text: str
    shade: int  # 0 is active, 1 inactive, then other states.


@dataclass
class Timeline(Widget):
    """States over time, one bar per entity."""

    lanes: list[tuple[str, list[Segment]]]
    start: float
    end: float
    ticks: list[tuple[float, str]]
    SHADES = (BLACK, LIGHT, DARK, WHITE)

    def height(self, m: Metrics, width: float) -> float:
        named = any(name for name, _ in self.lanes)
        return len(self.lanes) * (44 if named else 28) + 22

    def paint(self, c: Canvas, x: float, y: float, width: float, height: float) -> None:
        def x_at(time: float) -> float:
            return x + (time - self.start) / (self.end - self.start) * width

        named = any(name for name, _ in self.lanes)
        for name, segments in self.lanes:
            if named:
                c.text(x, y + 14, name, 15, width=width)
                y += 18
            for segment in segments:
                left = x_at(max(segment.start, self.start))
                wide = x_at(min(segment.end, self.end)) - left
                fill = self.SHADES[segment.shade % 4]
                c.rect(left, y, wide, 22, fill)
                color = BLACK if fill in (WHITE, LIGHT) else WHITE
                if wide > c.text_width(segment.text, 14) + 8:
                    c.text(left + 5, y + 16, segment.text, 14, color=color)
            c.hline(x, y, width, BLACK)
            c.hline(x, y + 21, width, BLACK)
            y += 26 if named else 28
        _paint_ticks(c, self.ticks, x_at, y + 14, x, x + width)


@dataclass
class Forecast:
    label: str
    condition: str | None
    high: str
    low: str = ""
    night: bool = False


@dataclass
class Weather(Widget):
    """Current conditions, then daily columns or an hourly chart."""

    condition: str | None
    night: bool
    temperature: str
    secondary: str = ""  # Next to the temperature, after a slash.
    text: str = ""
    name: str = ""
    forecast: list[Forecast] = field(default_factory=list)
    chart: Chart | None = None
    current: bool = True

    @property
    def stretch(self) -> float:
        return 1 if self.chart else 0.2

    def height(self, m: Metrics, width: float) -> float:
        tall = 8.0 + (72 if self.current else 0)
        if self.forecast:
            tall += 104
        if self.chart:
            tall += self.chart.height(m, width - 2 * PAD) + 4
        return tall

    def paint(self, c: Canvas, x: float, y: float, width: float, height: float) -> None:
        c.frame(x, y, width, height)
        spare = 0 if self.chart else height - self.height(c, width)
        top = y + 4 + spare / 2
        if self.current:
            self._paint_current(c, x, top, width)
            top += 72
        if self.chart:
            self.chart.paint(c, x + PAD, top, width - 2 * PAD, y + height - 8 - top)
        elif self.forecast:
            self._paint_forecast(c, x + 6, top, width - 12)

    def _paint_current(self, c: Canvas, x: float, y: float, width: float) -> None:
        draw_weather(c.pen.at(x + 14, y + 7, zoom=0.72), self.condition, self.night)
        left = x + 98
        right = x + width - PAD
        size = 48 if width > 330 else 36
        base = y + 36 + size * 0.36
        left += c.text(left, base, self.temperature, size, bold=True, width=right - left)
        if self.secondary and right - left > 60:
            left += c.text(left, base, " / ", size, color=DARK)
            left += c.text(left, base, self.secondary, size, bold=True, width=right - left)
        room = right - left - 14
        if room > 60:
            if self.name:
                c.text(right, base - 18, self.name, 15, anchor="r", color=DARK, width=room)
            c.text(right, base, self.text, 18, bold=True, anchor="r", width=room)

    def _paint_forecast(self, c: Canvas, x: float, y: float, width: float) -> None:
        shown = self.forecast[: max(1, int(width // 52))]
        wide = width / len(shown)
        for index, day in enumerate(shown):
            middle = x + (index + 0.5) * wide
            c.text(middle, y + 15, day.label, 15, anchor="m", width=wide - 4)
            draw_weather(c.pen.at(middle - 25, y + 21, zoom=0.5), day.condition, day.night)
            c.text(middle, y + 80, day.high, 18, bold=True, anchor="m", width=wide - 2)
            if day.low:
                c.text(middle, y + 98, day.low, 15, anchor="m", color=DARK, width=wide - 2)
