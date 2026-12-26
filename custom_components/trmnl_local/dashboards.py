"""Finds the dashboards and views the user can choose from."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.lovelace.const import LOVELACE_DATA, ConfigNotFound
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .messages import async_load_messages

DEFAULT = "lovelace"
AUTOMATIC = "auto"
# Generated dashboards that show a map or a website, which can't be drawn.
NOT_DRAWABLE = {"iframe", "map"}


class DashboardNotFound(HomeAssistantError):
    """The chosen dashboard or view is gone."""


@dataclass(frozen=True)
class Choice:
    """A view, as saved in the settings: "dashboard/view"."""

    key: str
    label: str


async def async_list(hass: HomeAssistant) -> list[Choice]:
    """Every view that can be drawn, by dashboard."""
    overview = (await async_load_messages(hass))("overview")
    choices = []
    for url in _urls(hass):
        title = _title(hass, url) or (overview if url == DEFAULT else url)
        config = await _async_load(hass, url)
        if config is None or "strategy" in config:
            kind = config["strategy"].get("type") if config else None
            if kind not in NOT_DRAWABLE:
                choices.append(Choice(f"{url}/{AUTOMATIC}", title))
            continue
        views = config.get("views") or []
        for index, view in enumerate(views):
            name = view.get("title") or view.get("path") or f"{index + 1}"
            label = f"{title} › {name}" if len(views) > 1 else title
            choices.append(Choice(f"{url}/{view.get('path') or index}", label))
    return choices


async def async_view(hass: HomeAssistant, key: str) -> dict[str, Any] | None:
    """A view's config, or None if Home Assistant generates it."""
    url, _, name = key.partition("/")
    if url not in _urls(hass):
        raise DashboardNotFound(f"dashboard {url} doesn't exist")
    config = await _async_load(hass, url)
    if config is None or "strategy" in config:
        return None
    views = config.get("views") or []
    for index, view in enumerate(views):
        if name in (view.get("path"), str(index)) and (
            view.get("path") == name or not any(v.get("path") == name for v in views)
        ):
            return None if "strategy" in view else view
    # The dashboard was generated when it was chosen, and has cards now.
    if name == AUTOMATIC and views:
        return views[0]
    raise DashboardNotFound(f"view {name} doesn't exist in dashboard {url}")


def _urls(hass: HomeAssistant) -> list[str]:
    dashboards = hass.data[LOVELACE_DATA].dashboards
    return [DEFAULT, *(url for url in dashboards if url not in (None, DEFAULT))]


def _title(hass: HomeAssistant, url: str) -> str | None:
    dashboard = hass.data[LOVELACE_DATA].dashboards.get(url)
    config = dashboard.config if dashboard else None
    return (config or {}).get("title")


async def _async_load(hass: HomeAssistant, url: str) -> dict[str, Any] | None:
    dashboards = hass.data[LOVELACE_DATA].dashboards
    dashboard = dashboards.get(url) or dashboards.get(None)
    if dashboard is None:
        return None
    try:
        return await dashboard.async_load(False)
    except ConfigNotFound:
        return None
