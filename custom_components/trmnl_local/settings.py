"""The settings changed from the device's page, and when the device wakes next."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any, Self

MIN_REFRESH_MINUTES = 5
MAX_REFRESH_MINUTES = 240
MIN_SLEEP = timedelta(seconds=300)


@dataclass(frozen=True)
class Settings:
    refresh_minutes: int = 30
    sleep: bool = True
    sleep_from: time = time(23, 0)
    sleep_until: time = time(5, 0)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Self:
        return cls(
            refresh_minutes=data["refresh_minutes"],
            sleep=data["sleep"],
            sleep_from=time.fromisoformat(data["sleep_from"]),
            sleep_until=time.fromisoformat(data["sleep_until"]),
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "refresh_minutes": self.refresh_minutes,
            "sleep": self.sleep,
            "sleep_from": self.sleep_from.isoformat(),
            "sleep_until": self.sleep_until.isoformat(),
        }

    def is_asleep(self, local: datetime) -> bool:
        """Whether a local time falls inside the sleep hours."""
        if not self.sleep or self.sleep_from == self.sleep_until:
            return False
        now = local.time()
        if self.sleep_from < self.sleep_until:
            return self.sleep_from <= now < self.sleep_until
        return now >= self.sleep_from or now < self.sleep_until


def next_wake(now: datetime, settings: Settings) -> datetime:
    """When the device should call next. `now` carries the local time zone."""
    start = now.astimezone(UTC)
    wake = start + timedelta(minutes=settings.refresh_minutes)
    for moment in (start, wake):
        local = moment.astimezone(now.tzinfo)
        if settings.is_asleep(local):
            wake = _next_occurrence(local, settings.sleep_until)
            break
    return max(wake, start + MIN_SLEEP)


def _next_occurrence(local: datetime, target: time) -> datetime:
    """The next time the local clock shows `target`, in UTC.

    When the clocks go back, a time can happen twice: `fold` tries both.
    """
    after = local.astimezone(UTC)
    for days in (0, 1):
        for fold in (0, 1):
            candidate = datetime.combine(
                local.date() + timedelta(days=days),
                target.replace(fold=fold),
                local.tzinfo,
            ).astimezone(UTC)
            if candidate > after:
                return candidate
    raise AssertionError("tomorrow is always later")
