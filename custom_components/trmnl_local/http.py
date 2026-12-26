"""The endpoints the device calls.

Home Assistant's own login can't protect them, because the device can't log in.
Each one does its own check instead.
"""

from __future__ import annotations

from http import HTTPStatus
import json
import logging
from typing import Any

from aiohttp import web

from homeassistant.core import HomeAssistant
from homeassistant.helpers.http import HomeAssistantView

from .const import DOMAIN
from .server import TrmnlServer, loaded_servers

_LOGGER = logging.getLogger(__name__)

MAX_LOG_BYTES = 32 * 1024
MAX_LOG_ENTRIES = 20
MAX_LOG_CHARACTERS = 300


class _DeviceView(HomeAssistantView):
    requires_auth = False

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    def server(self, request: web.Request) -> TrmnlServer | None:
        """The server this device is paired with, if its token is right."""
        found = [s for s in loaded_servers(self.hass) if s.is_device(request.headers)]
        return found[0] if found else None

    def refuse(self) -> web.Response:
        # Returned, not raised: raising it counts as a failed Home Assistant login.
        _LOGGER.warning("Refused %s: unknown device or wrong token", self.url)
        return self.json({"message": "Unknown device"}, HTTPStatus.UNAUTHORIZED)


class SetupView(_DeviceView):
    url = "/api/setup"
    extra_urls = ["/api/setup/"]
    name = f"api:{DOMAIN}:setup"

    async def get(self, request: web.Request) -> web.Response:
        servers = loaded_servers(self.hass)
        for server in servers:
            if device := await server.async_pair(request.headers):
                break
        else:
            _LOGGER.warning("Refused /api/setup: pairing is closed")
            return self.json({"status": 404, "message": "Pairing is closed"}, HTTPStatus.NOT_FOUND)
        # A device shows one screen, so it leaves the one it had before.
        for other in servers:
            if other is not server and other.store.device and other.store.device.mac == device.mac:
                await other.async_unpair()
        return self.json(
            {
                "status": 200,
                "api_key": device.token,
                "friendly_id": device.friendly_id,
                "image_url": "",
                "message": "Paired with Home Assistant",
            }
        )


class DisplayView(_DeviceView):
    url = "/api/display"
    extra_urls = ["/api/display/"]
    name = f"api:{DOMAIN}:display"

    async def get(self, request: web.Request) -> web.Response:
        if (server := self.server(request)) is None:
            return self.refuse()
        answer = await server.async_display(request.headers, str(request.url.origin()))
        if answer is None:
            return self.json({"message": "No image yet"}, HTTPStatus.SERVICE_UNAVAILABLE)
        return self.json(answer)


class ImageView(_DeviceView):
    url = f"/api/{DOMAIN}/image/{{name}}.png"
    name = f"api:{DOMAIN}:image"

    async def get(self, request: web.Request, name: str) -> web.Response:
        images = [server.image(name) for server in loaded_servers(self.hass)]
        if (png := next(filter(None, images), None)) is None:
            return web.Response(status=HTTPStatus.NOT_FOUND)
        return web.Response(
            body=png, content_type="image/png", headers={"Cache-Control": "no-store"}
        )


class LogView(_DeviceView):
    """Copies the device's messages to Home Assistant's log.

    The device keeps its messages and sends them again until it gets a 2xx, so a
    body we can't use is dropped with the usual 204.
    """

    url = "/api/log"
    extra_urls = ["/api/log/"]
    name = f"api:{DOMAIN}:log"

    async def post(self, request: web.Request) -> web.Response:
        if (server := self.server(request)) is None:
            return self.refuse()
        body = bytearray()
        async for chunk in request.content.iter_chunked(4096):
            body += chunk
            if len(body) > MAX_LOG_BYTES:
                _LOGGER.warning("Dropped a device log over %s bytes", MAX_LOG_BYTES)
                return web.Response(status=HTTPStatus.NO_CONTENT)
        self._write(server, bytes(body))
        return web.Response(status=HTTPStatus.NO_CONTENT)

    def _write(self, server: TrmnlServer, body: bytes) -> None:
        try:
            entries = json.loads(body)["logs"]
        except ValueError, TypeError, KeyError, RecursionError:
            entries = None
        if not isinstance(entries, list):
            _LOGGER.warning("Dropped a device log that isn't valid")
            return
        for entry in entries[:MAX_LOG_ENTRIES]:
            fields = entry if isinstance(entry, dict) else {"message": entry}
            level = logging.INFO if fields.get("level") in ("debug", "info") else logging.WARNING
            _LOGGER.log(level, "Device: %s", _clean(server, fields.get("message", "(no message)")))


def _clean(server: TrmnlServer, message: Any) -> str:
    """One short line, without the token."""
    text = str(message)
    if device := server.store.device:
        text = text.replace(device.token, "***")
    text = "".join(c if c.isprintable() else " " for c in text)
    return " ".join(text.split())[:MAX_LOG_CHARACTERS]


VIEWS = (SetupView, DisplayView, ImageView, LogView)
