"""The integration's own texts, in Home Assistant's language."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers.translation import async_get_translations

from .const import DOMAIN


class Messages:
    """Looks up texts from the `exceptions` part of the translations."""

    def __init__(self, texts: dict[str, str]) -> None:
        self._texts = texts

    def __call__(self, key: str, **values: str) -> str:
        text = self._texts.get(f"component.{DOMAIN}.exceptions.{key}.message", key)
        for name, value in values.items():
            text = text.replace(f"{{{name}}}", value)
        return text


async def async_load_messages(hass: HomeAssistant) -> Messages:
    language = hass.config.language
    return Messages(await async_get_translations(hass, language, "exceptions", {DOMAIN}))
