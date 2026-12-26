"""Arranges a view's cards on the screen and draws it.

A browser scrolls, a panel can't. So the view is drawn at the largest scale at
which everything fits. If it doesn't fit at the smallest one, the last cards
are left out and the footer says how many.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import threading

from .canvas import Canvas, Metrics, encode_png
from .pen import BLACK, DARK
from .widgets import GAP, Badges, Beside, Stack, Widget

SCALES = (1.5, 1.35, 1.2, 1.1, 1.0, 0.9, 0.8, 0.72, 0.65)
MARGIN = 4
FOOTER = 22
# The OG's frame covers the last 7 rows or so of its panel.
BOTTOM = 14
FULL = 1000  # As many grid columns as there are.
# The OG refuses images over 90,000 bytes. Larger panels have more memory.
MAX_BYTES_OG = 90_000
MAX_BYTES = 750_000

# Fonts are shared between threads, and one drawing at a time is plenty.
_lock = threading.Lock()


@dataclass
class Cell:
    """A card and where it wants to be."""

    widget: Widget
    span: int = 12  # Out of 12 columns per section.
    column: int | None = None  # For the sidebar and grid layouts.


@dataclass
class Section:
    cells: list[Cell]
    span: int = 1


@dataclass
class View:
    """`kind` is sections, masonry, panel or columns."""

    kind: str
    sections: list[Section]
    badges: list[tuple[str | None, str, bool]] = field(default_factory=list)
    header: Widget | None = None
    max_columns: int = 4
    weights: list[float] = field(default_factory=list)
    footer: str = ""


@dataclass(frozen=True)
class Drawing:
    png: bytes
    hidden: int  # Cards that didn't fit.


def render(view: View, width: int = 800, height: int = 480) -> Drawing:
    """Draw the view as a 2-bit grayscale PNG."""
    limit = MAX_BYTES_OG if width * height <= 800 * 480 else MAX_BYTES
    with _lock:
        for dither in (True, False):
            canvas = _draw(view, width, height, dither)
            png = encode_png(canvas.finish())
            if len(png) < limit:
                return Drawing(png, canvas.hidden)
    raise ValueError(f"the image is too large for the device: {len(png)} bytes")


def _draw(view: View, width: int, height: int, dither: bool) -> Canvas:
    # Larger panels are also denser, so not everything grows with the size.
    base = max(1.0, width / 1040)
    oversampling = 4 if width * height <= 1_000_000 else 2
    factors = list(SCALES)
    while True:
        scale, root = _choose(view, width, height, base, oversampling, factors)
        canvas = Canvas(width, height, scale, oversampling, dither=dither)
        _paint(canvas, view, root, base)
        # Enlarging is only worth it if no text gets cut because of it.
        if not canvas.shortened or scale <= base:
            return canvas
        factors = [factor for factor in factors if factor * base < scale]


def _paint(canvas: Canvas, view: View, root: Widget, base: float) -> None:
    scale = canvas.scale
    floor = canvas.height - BOTTOM / scale * base
    bottom = floor - MARGIN
    if view.footer:
        bottom -= FOOTER / scale * base - MARGIN
    root.paint(canvas, MARGIN, MARGIN, canvas.width - 2 * MARGIN, bottom - MARGIN)
    if view.footer:
        size = 15 / scale * base
        line = floor - 5 / scale * base
        canvas.text(canvas.width - MARGIN - 2, line, view.footer, size, anchor="r")
        if canvas.hidden:
            left = MARGIN + 2
            canvas.icon("mdi:dots-horizontal", left, line - size, size * 1.2, BLACK)
            canvas.text(left + size * 1.5, line, f"+{canvas.hidden}", size, color=DARK)


def _choose(
    view: View,
    width: int,
    height: int,
    base: float,
    oversampling: int,
    factors: list[float],
) -> tuple[float, Widget]:
    """The largest scale at which the whole view fits."""
    for factor in factors:
        scale = factor * base
        metrics = Metrics(scale, oversampling)
        wide = width / scale - 2 * MARGIN
        tall = height / scale - BOTTOM / factor - 2 * MARGIN
        if view.footer:
            tall -= FOOTER / factor - MARGIN
        candidates = [arrange(view, n, metrics, wide) for n in _column_counts(view, wide)]
        for root in candidates:
            if root.height(metrics, wide) <= tall:
                return scale, root
    return scale, candidates[0]


def _column_counts(view: View, width: float) -> list[int]:
    """Possible column counts, most columns first."""
    if view.kind in ("panel", "columns"):
        return [1]
    cards = len(view.sections) if view.kind == "sections" else len(view.sections[0].cells)
    if view.kind == "sections":
        cards = sum(section.span for section in view.sections)
    room = int((width + GAP) // (300 + GAP))
    if room < 2 and width >= 490:
        room = 2
    most = max(1, min(room, view.max_columns, cards))
    return list(range(most, 0, -1))


def arrange(view: View, columns: int, m: Metrics, width: float) -> Widget:
    """Turn the view into nested containers for a number of columns."""
    match view.kind:
        case "sections":
            body = _sections(view, columns, m, width)
        case "columns":
            body = _columns(view)
        case "panel":
            cells = [cell.widget for cell in view.sections[0].cells]
            body = cells[0] if len(cells) == 1 else Stack(cells)
        case _:
            cells = [cell.widget for cell in view.sections[0].cells]
            body = _masonry(cells, columns, m, width)
    top: list[Widget] = [Badges(view.badges)] if view.badges else []
    if view.header:
        top.insert(0, view.header)
    return Stack([*top, body]) if top else body


def _sections(view: View, columns: int, m: Metrics, width: float) -> Widget:
    if columns == 1 or all(section.span == 1 for section in view.sections):
        stacks: list[Widget] = [flow(section.cells, 12) for section in view.sections]
        return _masonry(stacks, columns, m, width, gap=GAP * 1.5)
    bands: list[Widget] = []
    band: list[tuple[Widget, float]] = []
    used = 0
    for section in view.sections:
        span = min(section.span, columns)
        if used + span > columns:
            bands.append(Beside(band, columns))
            band, used = [], 0
        band.append((flow(section.cells, 12 * span), span))
        used += span
    bands.append(Beside(band, columns))
    return Stack(bands)


def _masonry(
    cards: list[Widget], columns: int, m: Metrics, width: float, gap: float = GAP
) -> Widget:
    """Each card goes to the shortest column, like the default view."""
    if columns == 1:
        return Stack(cards, gap)
    stacks: list[list[Widget]] = [[] for _ in range(columns)]
    heights = [0.0] * columns
    wide = (width - GAP * (columns - 1)) / columns
    for card in cards:
        shortest = min(range(columns), key=heights.__getitem__)
        stacks[shortest].append(card)
        heights[shortest] += card.height(m, wide) + gap
    return Beside([(Stack(stack, gap), 1) for stack in stacks])


def _columns(view: View) -> Widget:
    """Columns the user laid out: a sidebar, or a CSS grid."""
    stacks: list[list[Widget]] = [[] for _ in view.weights]
    for index, cell in enumerate(view.sections[0].cells):
        column = index if cell.column is None else cell.column
        stacks[column % len(stacks)].append(cell.widget)
    used = [(Stack(stack), w) for stack, w in zip(stacks, view.weights, strict=True) if stack]
    return Beside(used)


def flow(cells: list[Cell], total: int) -> Stack:
    """Fill rows of a 12-column grid, like a section does."""
    rows: list[Widget] = []
    row: list[tuple[Widget, float]] = []
    used = 0

    def finish() -> None:
        nonlocal row, used
        if len(row) == 1 and used == total:
            rows.append(row[0][0])
        elif row:
            rows.append(Beside(row, total))
        row, used = [], 0

    for cell in cells:
        span = min(cell.span, total)
        if used + span > total:
            finish()
        row.append((cell.widget, span))
        used += span
    finish()
    return Stack(rows)
