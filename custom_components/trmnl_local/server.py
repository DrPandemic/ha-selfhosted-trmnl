"""Pairing, drawing, check-ins and alerts. `http.py` is the thin layer on top."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime, timedelta
import hashlib
import hmac
import logging
import math
import re
import secrets
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_LOVELACE_UPDATED
from homeassistant.core import CALLBACK_TYPE, CoreState, Event, HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.network import NoURLAvailableError, get_url
from homeassistant.util import dt as dt_util

from .cards import async_build_view, message_view
from .const import (
    CONF_DATE_FORMAT,
    CONF_LOW_BATTERY,
    CONF_SERVER,
    CONF_SHOW_TIME,
    CONF_VIEW,
    DOMAIN,
    SIGNAL_UPDATE,
)
from .dashboards import DEFAULT, DashboardNotFound, async_view
from .home import Home, to_number
from .messages import Messages
from .settings import next_wake
from .store import CheckIn, Device, TrmnlStore
from .view import render

_LOGGER = logging.getLogger(__name__)

type TrmnlConfigEntry = ConfigEntry[TrmnlServer]

PAIRING_WINDOW = timedelta(minutes=10)
MISSED_CHECK_INS = 3
ALERT_GRACE = timedelta(minutes=5)
RESTART_GRACE = timedelta(minutes=15)
BATTERY_RECOVERY = 0.1
# The sizes a screen may claim to have.
SMALLEST, LARGEST = 200, 2600

_MAC = re.compile(r"[0-9A-F]{2}(:[0-9A-F]{2}){5}")


class TrmnlServer:
    """Serves one dashboard view to one device."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: TrmnlConfigEntry,
        store: TrmnlStore,
        messages: Messages,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.store = store
        self.messages = messages
        self.image_updated: datetime = dt_util.utcnow()
        self._images: dict[str, bytes] = {}  # Previous and current, oldest first.
        self._preview: bytes | None = None
        self.pairing_until: datetime | None = None
        self._cancel_pairing: CALLBACK_TYPE | None = None
        self._battery_low = False
        self._cancel_alert: CALLBACK_TYPE | None = None

    @property
    def signal(self) -> str:
        return SIGNAL_UPDATE.format(self.entry.entry_id)

    def _notification(self, kind: str) -> str:
        return f"{DOMAIN}_{self.entry.entry_id}_{kind}"

    @callback
    def _notify(self, kind: str, **values: str) -> None:
        persistent_notification.async_create(
            self.hass,
            self.messages(f"{kind}_text", name=self.entry.title, **values),
            self.messages(f"{kind}_title", name=self.entry.title, **values),
            self._notification(kind),
        )

    @callback
    def _dismiss(self, kind: str) -> None:
        persistent_notification.async_dismiss(self.hass, self._notification(kind))

    # Pairing

    @property
    def address(self) -> str:
        """What to type in the device's server field."""
        if server := self.entry.options.get(CONF_SERVER):
            return server
        try:
            return get_url(self.hass, allow_cloud=False).rstrip("/")
        except NoURLAvailableError:
            return "http://<home-assistant>:8123"

    @property
    def is_pairing(self) -> bool:
        return self.pairing_until is not None and dt_util.utcnow() < self.pairing_until

    @callback
    def open_pairing(self, until: datetime | None = None) -> None:
        """Let the next device that asks in. Only one TRMNL can wait at a time."""
        for server in (self, *loaded_servers(self.hass)):
            server.close_pairing()
        self.pairing_until = until or dt_util.utcnow() + PAIRING_WINDOW
        self._cancel_pairing = async_track_point_in_utc_time(
            self.hass, self._pairing_expired, self.pairing_until
        )
        self._notify("pairing", address=self.address)
        async_dispatcher_send(self.hass, self.signal)
        _LOGGER.info("Pairing is open for %s", self.entry.title)

    @callback
    def close_pairing(self) -> None:
        if self.pairing_until is None:
            return
        self.pairing_until = None
        if self._cancel_pairing:
            self._cancel_pairing()
            self._cancel_pairing = None
        self._dismiss("pairing")
        async_dispatcher_send(self.hass, self.signal)

    @callback
    def _pairing_expired(self, _now: datetime) -> None:
        self._cancel_pairing = None
        self.close_pairing()

    async def async_pair(self, headers: Mapping[str, str]) -> Device | None:
        """Pair the device if pairing is open. Only the first one gets in."""
        mac = headers.get("ID", "").strip().upper()
        if not self.is_pairing or not _MAC.fullmatch(mac):
            return None
        self.close_pairing()
        width, height = _screen_size(headers) or (800, 480)
        device = Device(mac, secrets.token_urlsafe(24), secrets.token_hex(3).upper(), width, height)
        await self._async_set_device(device)
        _LOGGER.info("Paired device %s with %s", mac, self.entry.title)
        return device

    async def async_unpair(self) -> None:
        self.close_pairing()
        await self._async_set_device(None)

    async def _async_set_device(self, device: Device | None) -> None:
        self.store.device = device
        self.store.check_in = None
        self._images.clear()
        self._preview = None
        self._battery_low = False
        self._dismiss("battery")
        self._watch_check_ins()
        await self.store.async_save()
        async_dispatcher_send(self.hass, self.signal)

    def is_device(self, headers: Mapping[str, str]) -> bool:
        """Check the MAC and token, without revealing which one is wrong."""
        if (device := self.store.device) is None:
            return False
        mac = headers.get("ID", "").strip().upper()
        token = headers.get("Access-Token", "")
        mac_ok = hmac.compare_digest(_bytes(mac), _bytes(device.mac))
        token_ok = hmac.compare_digest(_bytes(token), _bytes(device.token))
        return mac_ok and token_ok

    # Display

    async def async_display(self, headers: Mapping[str, str], origin: str) -> dict[str, Any] | None:
        """Draw the screen and answer a check-in. None if there is nothing to show.

        `origin` is the address the device used, so it can fetch the image there too.
        """
        device = self.store.device
        assert device is not None
        if (size := _screen_size(headers)) and size != (device.width, device.height):
            device = self.store.device = replace(device, width=size[0], height=size[1])
        if self.hass.state is CoreState.running:
            self.store.readings.check_in(self.hass.states)
            try:
                png = await self._async_draw()
            except Exception:
                _LOGGER.exception("Drawing failed, keeping the last image")
            else:
                self._keep_image(device, png)
        else:
            # Entities are still loading, and the screen would stay half empty until
            # the next check-in. The device retries on its own.
            _LOGGER.warning("Not drawing yet, Home Assistant is still starting")
        if not self._images:
            return None

        name = next(reversed(self._images))
        now = dt_util.now()
        wake = next_wake(now, self.store.settings)
        # The device may have been unpaired or replaced while drawing.
        if self.store.device is device:
            await self._async_check_in(now, wake, headers)
        server = self.entry.options.get(CONF_SERVER) or origin
        # Never add "status": 500 or "reset_firmware": true, they reset the device.
        return {
            "status": 0,
            "image_url": f"{server}/api/{DOMAIN}/image/{name}.png",
            "filename": name,
            "refresh_rate": math.ceil((wake - now).total_seconds()),
            "reset_firmware": False,
            "update_firmware": False,
            "firmware_url": "",
            "special_function": "none",
        }

    def image(self, name: str) -> bytes | None:
        return self._images.get(name)

    async def async_preview(self) -> bytes:
        """What the device shows, or a new drawing if the dashboard changed since."""
        if self._preview is None:
            self._preview = await self._async_draw()
        return self._preview

    async def _async_draw(self) -> bytes:
        options = self.entry.options
        home = Home(self.hass, self.messages, options.get(CONF_DATE_FORMAT), self.store.readings)
        await home.async_prepare()
        try:
            config = await async_view(self.hass, self.entry.options[CONF_VIEW])
        except DashboardNotFound as error:
            _LOGGER.warning("Nothing to draw: %s", error)
            view = message_view(home, "missing_dashboard")
        else:
            view = await async_build_view(home, config)
        if self.entry.options.get(CONF_SHOW_TIME, True):
            view.footer = home.stamp()
        device = self.store.device
        size = (device.width, device.height) if device else (800, 480)
        drawing = await self.hass.async_add_executor_job(render, view, *size)
        if drawing.hidden:
            _LOGGER.info("%s cards of %s didn't fit", drawing.hidden, self.entry.title)
        return drawing.png

    def _keep_image(self, device: Device, png: bytes) -> None:
        # Keyed with the token so the URL can't be guessed from the picture.
        # The device accepts names of up to 31 characters.
        name = hmac.new(_bytes(device.token), png, hashlib.sha256).hexdigest()[:30]
        self._images.pop(name, None)
        self._images[name] = self._preview = png
        while len(self._images) > 2:
            del self._images[next(iter(self._images))]
        self.image_updated = dt_util.utcnow()

    # Check-ins and alerts

    async def _async_check_in(
        self, now: datetime, wake: datetime, headers: Mapping[str, str]
    ) -> None:
        battery = to_number(headers.get("Battery-Voltage"))
        signal = to_number(headers.get("RSSI"))
        self.store.check_in = CheckIn(
            at=dt_util.as_utc(now),
            next=wake,
            battery=battery,
            signal=None if signal is None else round(signal),
            firmware=headers.get("FW-Version", "")[:32] or None,
        )
        self._watch_check_ins()
        self._check_battery(battery)
        async_dispatcher_send(self.hass, self.signal)
        await self.store.async_save()

    @callback
    def async_start(self) -> None:
        """Resume the missed check-in alert, and follow the dashboard's changes."""
        # The device couldn't check in while HA was down, so give it time to retry.
        self._watch_check_ins(not_before=dt_util.utcnow() + RESTART_GRACE)
        self.entry.async_on_unload(
            self.hass.bus.async_listen(EVENT_LOVELACE_UPDATED, self._dashboard_changed)
        )

    @callback
    def async_stop(self) -> None:
        if self._cancel_alert:
            self._cancel_alert()
            self._cancel_alert = None

    @callback
    def _dashboard_changed(self, event: Event) -> None:
        """The preview follows edits. The device gets them at its next check-in."""
        dashboard = self.entry.options[CONF_VIEW].partition("/")[0]
        if (event.data.get("url_path") or DEFAULT) == dashboard:
            self._preview = None
            self.image_updated = dt_util.utcnow()
            async_dispatcher_send(self.hass, self.signal)

    @callback
    def _watch_check_ins(self, not_before: datetime | None = None) -> None:
        self.async_stop()
        self._dismiss("missed")
        if (check_in := self.store.check_in) is None:
            return
        deadline = check_in.next
        for _ in range(MISSED_CHECK_INS - 1):
            deadline = next_wake(dt_util.as_local(deadline), self.store.settings)
        deadline += ALERT_GRACE
        if not_before:
            deadline = max(deadline, not_before)

        @callback
        def alert(_now: datetime) -> None:
            self._cancel_alert = None
            last = dt_util.as_local(check_in.at).strftime("%Y-%m-%d %H:%M")
            self._notify("missed", last=last)

        self._cancel_alert = async_track_point_in_utc_time(self.hass, alert, deadline)

    @callback
    def _check_battery(self, voltage: float | None) -> None:
        threshold = self.entry.options.get(CONF_LOW_BATTERY)
        if threshold is None or voltage is None:
            return
        if voltage < threshold and not self._battery_low:
            self._battery_low = True
            self._notify("battery", voltage=f"{voltage:.2f}")
        elif voltage >= threshold + BATTERY_RECOVERY and self._battery_low:
            self._battery_low = False
            self._dismiss("battery")

    # Settings

    async def async_change_settings(self, **changes: Any) -> None:
        """Save a setting. The device gets it at its next check-in."""
        self.store.settings = replace(self.store.settings, **changes)
        await self.store.async_save()
        async_dispatcher_send(self.hass, self.signal)


@callback
def loaded_servers(hass: HomeAssistant) -> list[TrmnlServer]:
    entries: list[TrmnlConfigEntry] = hass.config_entries.async_loaded_entries(DOMAIN)
    return [entry.runtime_data for entry in entries]


def _screen_size(headers: Mapping[str, str]) -> tuple[int, int] | None:
    """The size the device reports, if it makes sense."""
    size = [to_number(headers.get(name)) for name in ("Width", "Height")]
    if all(side is not None and SMALLEST <= side <= LARGEST for side in size):
        return int(size[0] or 0), int(size[1] or 0)
    return None


def _bytes(text: str) -> bytes:
    return text.encode("utf-8", "surrogateescape")
