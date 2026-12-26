"""Shapes in Pillow, described like SVG.

Everything is drawn on an oversized image that is scaled down later, which
smooths the edges.
"""

from __future__ import annotations

import math
import re

from PIL import ImageDraw

BLACK, DARK, LIGHT, WHITE = 0, 85, 170, 255

type Point = tuple[float, float]

_TOKEN = re.compile(r"[A-Za-z]|-?(?:\d+\.?\d*|\.\d+)")
_CURVE_STEPS = 24


def flatten(path: str) -> list[tuple[list[Point], bool]]:
    """Turn SVG path data into (points, closed) polylines.

    Supports the commands the icons use: M, L, H, V, C, A and Z.
    """
    tokens = _TOKEN.findall(path)
    lines: list[tuple[list[Point], bool]] = []
    points: list[Point] = []
    x = y = 0.0
    command = ""
    i = 0

    def take(count: int) -> list[float]:
        nonlocal i
        values = [float(token) for token in tokens[i : i + count]]
        i += count
        return values

    while i < len(tokens):
        if tokens[i].isalpha():
            command = tokens[i]
            i += 1
        relative = command.islower()
        ox, oy = (x, y) if relative else (0.0, 0.0)
        match command.upper():
            case "M":
                if points:
                    lines.append((points, False))
                dx, dy = take(2)
                x, y = ox + dx, oy + dy
                points = [(x, y)]
                command = "l" if relative else "L"
            case "L":
                dx, dy = take(2)
                x, y = ox + dx, oy + dy
                points.append((x, y))
            case "H":
                x = ox + take(1)[0]
                points.append((x, y))
            case "V":
                y = oy + take(1)[0]
                points.append((x, y))
            case "C":
                x1, y1, x2, y2, x3, y3 = take(6)
                start = (x, y)
                x, y = ox + x3, oy + y3
                points += _bezier(start, (ox + x1, oy + y1), (ox + x2, oy + y2), (x, y))
            case "A":
                radius, _, _, large, sweep, dx, dy = take(7)
                start = (x, y)
                x, y = ox + dx, oy + dy
                points += _arc(start, (x, y), radius, bool(large), bool(sweep))
            case "Z":
                lines.append((points, True))
                x, y = points[0]
                points = []
            case _:
                raise ValueError(f"unsupported path command {command!r}")
    if points:
        lines.append((points, False))
    return lines


def _bezier(a: Point, b: Point, c: Point, d: Point) -> list[Point]:
    points = []
    for step in range(1, _CURVE_STEPS + 1):
        t = step / _CURVE_STEPS
        weights = ((1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t**3)
        points.append(
            tuple(
                sum(w * p[axis] for w, p in zip(weights, (a, b, c, d), strict=True))
                for axis in (0, 1)
            )
        )
    return points


def _arc(a: Point, b: Point, radius: float, large: bool, sweep: bool) -> list[Point]:
    """Circular arc between two points, with SVG's flags."""
    half = math.dist(a, b) / 2
    radius = max(radius, half)
    offset = math.sqrt(radius * radius - half * half) / (2 * half)
    if large == sweep:
        offset = -offset
    cx = (a[0] + b[0]) / 2 - offset * (b[1] - a[1])
    cy = (a[1] + b[1]) / 2 + offset * (b[0] - a[0])
    start = math.atan2(a[1] - cy, a[0] - cx)
    turn = (math.atan2(b[1] - cy, b[0] - cx) - start) % math.tau
    if not sweep:
        turn -= math.tau
    steps = 2 * _CURVE_STEPS
    return [
        (
            cx + radius * math.cos(start + turn * step / steps),
            cy + radius * math.sin(start + turn * step / steps),
        )
        for step in range(1, steps + 1)
    ]


class Pen:
    """Draws in local units on an image that is `scale` times larger."""

    def __init__(self, draw: ImageDraw.ImageDraw, scale: float, x: float = 0, y: float = 0) -> None:
        self.draw = draw
        self.scale = scale
        self.x = x
        self.y = y

    def at(self, x: float, y: float, zoom: float = 1) -> Pen:
        """A pen whose origin is at (x, y), optionally zoomed."""
        return Pen(self.draw, self.scale * zoom, self.x + x * self.scale, self.y + y * self.scale)

    def map(self, point: Point) -> Point:
        return self.x + point[0] * self.scale, self.y + point[1] * self.scale

    def circle(self, x: float, y: float, radius: float, fill: int) -> None:
        cx, cy = self.map((x, y))
        r = radius * self.scale
        # Pillow includes the far edge, SVG doesn't.
        self.draw.ellipse((cx - r, cy - r, cx + r - 1, cy + r - 1), fill=fill)

    def ring(self, x: float, y: float, radius: float, width: float, stroke: int, fill: int) -> None:
        self.circle(x, y, radius + width / 2, stroke)
        self.circle(x, y, radius - width / 2, fill)

    def rect(self, x: float, y: float, width: float, height: float, fill: int) -> None:
        x0, y0 = self.map((x, y))
        x1, y1 = self.map((x + width, y + height))
        box = (round(x0), round(y0), round(x1) - 1, round(y1) - 1)
        if box[2] >= box[0] and box[3] >= box[1]:
            self.draw.rectangle(box, fill=fill)

    def polygon(self, points: list[Point], fill: int) -> None:
        self.draw.polygon([self.map(point) for point in points], fill=fill)

    def polyline(
        self, points: list[Point], width: float, color: int, round_caps: bool = False
    ) -> None:
        """Connected segments with round joins."""
        for (x0, y0), (x1, y1) in zip(points, points[1:], strict=False):
            length = math.hypot(x1 - x0, y1 - y0)
            if not length:
                continue
            nx = (y1 - y0) / length * width / 2
            ny = (x0 - x1) / length * width / 2
            self.polygon(
                [
                    (x0 + nx, y0 + ny),
                    (x1 + nx, y1 + ny),
                    (x1 - nx, y1 - ny),
                    (x0 - nx, y0 - ny),
                ],
                color,
            )
        for x, y in points if round_caps else points[1:-1]:
            self.circle(x, y, width / 2, color)

    def path(
        self, data: str, *, fill: int | None = None, stroke: int | None = None, width: float = 5
    ) -> None:
        for points, closed in flatten(data):
            if fill is not None:
                self.polygon(points, fill)
            if stroke is not None:
                outline = [*points, points[0]] if closed else points
                self.polyline(outline, width, stroke, round_caps=True)
