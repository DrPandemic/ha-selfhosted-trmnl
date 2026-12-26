from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from custom_components.trmnl_local.settings import Settings, next_wake

HOME = ZoneInfo("America/New_York")
DEFAULT = Settings()


def at(day: str, clock: str, fold: int = 0) -> datetime:
    return datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=HOME, fold=fold)


@pytest.mark.parametrize(
    ("now", "settings", "expected"),
    [
        pytest.param("12:00", DEFAULT, "25T12:30", id="day"),
        pytest.param("22:29", DEFAULT, "25T22:59", id="last wake before sleep"),
        pytest.param("22:30", DEFAULT, "26T05:00", id="lands exactly on the start"),
        pytest.param("22:45", DEFAULT, "26T05:00", id="lands in sleep"),
        pytest.param("23:30", DEFAULT, "26T05:00", id="asleep before midnight"),
        pytest.param("02:00", DEFAULT, "25T05:00", id="asleep after midnight"),
        pytest.param("04:58", DEFAULT, "25T05:03", id="300 seconds minimum"),
        pytest.param("05:00", DEFAULT, "25T05:30", id="exactly at the end"),
        pytest.param("23:30", Settings(sleep=False), "26T00:00", id="sleep off"),
        pytest.param(
            "23:30",
            Settings(sleep_from=time(23), sleep_until=time(23)),
            "26T00:00",
            id="equal times",
        ),
        pytest.param(
            "13:50",
            Settings(sleep_from=time(14), sleep_until=time(16)),
            "25T16:00",
            id="same-day sleep",
        ),
        pytest.param(
            "16:30",
            Settings(sleep_from=time(14), sleep_until=time(16)),
            "25T17:00",
            id="after same-day sleep",
        ),
        pytest.param("12:00", Settings(refresh_minutes=240), "25T16:00", id="longest interval"),
    ],
)
def test_next_wake(now: str, settings: Settings, expected: str) -> None:
    wake = next_wake(at("2026-12-25", now), settings)
    assert wake.tzinfo is UTC
    assert wake.astimezone(HOME).strftime("%dT%H:%M") == expected


def test_clocks_go_forward() -> None:
    now = at("2027-03-13", "23:00")
    wake = next_wake(now, DEFAULT)
    assert wake == at("2027-03-14", "05:00")
    assert wake - now.astimezone(UTC) == timedelta(hours=5)


def test_clocks_go_back() -> None:
    now = at("2026-10-31", "23:00")
    wake = next_wake(now, DEFAULT)
    assert wake == at("2026-11-01", "05:00")
    assert wake - now.astimezone(UTC) == timedelta(hours=7)


def test_interval_ignores_clock_changes() -> None:
    awake = Settings(sleep=False)
    for now in (at("2027-03-14", "01:45"), at("2026-11-01", "01:45")):
        assert next_wake(now, awake) - now.astimezone(UTC) == timedelta(minutes=30)


def test_end_of_sleep_that_happens_twice() -> None:
    settings = Settings(sleep_until=time(1, 30))
    before = next_wake(at("2026-11-01", "00:30"), settings)
    assert before == at("2026-11-01", "01:30").astimezone(UTC)
    between = next_wake(at("2026-11-01", "01:10", fold=1), settings)
    assert between == at("2026-11-01", "01:30", fold=1).astimezone(UTC)


def test_end_of_sleep_that_never_happens() -> None:
    settings = Settings(sleep_until=time(2, 30))
    now = at("2027-03-14", "00:00")
    wake = next_wake(now, settings)
    assert wake.astimezone(HOME).strftime("%H:%M") == "03:30"


@pytest.mark.parametrize("day", ["2026-12-25", "2027-03-14", "2026-11-01"])
@pytest.mark.parametrize(
    "settings",
    [DEFAULT, Settings(refresh_minutes=5), Settings(sleep_from=time(1), sleep_until=time(2, 30))],
)
def test_wake_is_always_reasonable(day: str, settings: Settings) -> None:
    start = at(day, "00:00").astimezone(UTC)
    for minute in range(24 * 60):
        now = start + timedelta(minutes=minute)
        delay = next_wake(now.astimezone(HOME), settings) - now
        assert timedelta(seconds=300) <= delay <= timedelta(hours=8)


def test_round_trip() -> None:
    settings = Settings(45, False, time(22, 15), time(6, 30))
    assert Settings.from_dict(settings.as_dict()) == settings
