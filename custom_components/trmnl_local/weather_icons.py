"""Weather icons for the forecast cards. Each one fills a 100x80 box."""

from __future__ import annotations

import math

from .pen import BLACK, LIGHT, WHITE, Pen

CLOUD = "M25 74a17 17 0 0 1-1-34 23 23 0 0 1 44-5 20 20 0 0 1 5 39z"
SMALL_MOON = "M62 4a25 25 0 1 0 30 34 21 21 0 0 1-30-34z"
MOON = "M46 8a33 33 0 1 0 37 43 28 28 0 0 1-37-43z"
SMALL_SUN_RAYS = "M64 3v-1M82 10l3-3M90 28h5M46 10l-3-3M82 46l3 3"
DROPS = "M32 67l-4 9M50 67l-4 9M68 67l-4 9"
OUTER_DROPS = "M32 67l-4 9M68 67l-4 9"
STORM_DROPS = "M28 67l-4 9M74 67l-4 9"
BOLT = "M52 48L38 66h11l-5 13 17-19H50l6-12z"
FOG = "M14 70h70M24 78h50"
WIND = "M8 28h52a11 11 0 1 0-11-11M8 44h72a11 11 0 1 1-11 11M8 60h38a9 9 0 1 1-9 9"

RAISED = -14


def _cloud(pen: Pen, dy: float = 0) -> None:
    pen.at(0, dy).path(CLOUD, fill=LIGHT, stroke=BLACK)


def _flakes(pen: Pen, *xs: float) -> None:
    for x in xs:
        pen.circle(x, 72, 4.5, BLACK)


def _sunny(pen: Pen) -> None:
    pen.ring(50, 40, 18, 5, BLACK, WHITE)
    for turn in range(8):
        dx, dy = math.sin(turn * math.pi / 4), -math.cos(turn * math.pi / 4)
        pen.polyline(
            [(50 + 29 * dx, 40 + 29 * dy), (50 + 36 * dx, 40 + 36 * dy)],
            5,
            BLACK,
            round_caps=True,
        )


def _clear_night(pen: Pen) -> None:
    pen.path(MOON, fill=WHITE, stroke=BLACK)


def _partly_cloudy(pen: Pen) -> None:
    pen.ring(64, 28, 15, 5, BLACK, WHITE)
    pen.path(SMALL_SUN_RAYS, stroke=BLACK)
    _cloud(pen)


def _partly_cloudy_night(pen: Pen) -> None:
    pen.path(SMALL_MOON, fill=WHITE, stroke=BLACK)
    _cloud(pen)


def _fog(pen: Pen) -> None:
    _cloud(pen, RAISED)
    pen.path(FOG, stroke=BLACK)


def _rainy(pen: Pen) -> None:
    _cloud(pen, RAISED)
    pen.path(DROPS, stroke=BLACK)


def _snowy(pen: Pen) -> None:
    _cloud(pen, RAISED)
    _flakes(pen, 30, 49, 68)


def _snowy_rainy(pen: Pen) -> None:
    _cloud(pen, RAISED)
    pen.path(OUTER_DROPS, stroke=BLACK)
    _flakes(pen, 49)


def _lightning(pen: Pen) -> None:
    _cloud(pen, RAISED)
    pen.path(BOLT, fill=BLACK, stroke=WHITE, width=2)


def _lightning_rainy(pen: Pen) -> None:
    _lightning(pen)
    pen.path(STORM_DROPS, stroke=BLACK)


def _windy(pen: Pen) -> None:
    pen.path(WIND, stroke=BLACK)


# Home Assistant's weather conditions. Anything else gets the plain cloud.
ICONS = {
    "sunny": _sunny,
    "clear-night": _clear_night,
    "partlycloudy": _partly_cloudy,
    "cloudy": _cloud,
    "fog": _fog,
    "rainy": _rainy,
    "pouring": _rainy,
    "snowy": _snowy,
    "snowy-rainy": _snowy_rainy,
    "hail": _snowy,
    "lightning": _lightning,
    "lightning-rainy": _lightning_rainy,
    "windy": _windy,
    "windy-variant": _windy,
}


def draw_weather(pen: Pen, condition: str | None, night: bool) -> None:
    """Draw a condition in the 100x80 box at the pen's origin."""
    if condition == "partlycloudy" and night:
        _partly_cloudy_night(pen)
    else:
        ICONS.get(condition or "", _cloud)(pen)
