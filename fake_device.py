#!/usr/bin/env python3
"""Imitates the TRMNL OG firmware against a real server.

    ./fake_device.py http://homeassistant.local:8123 --pair   pair, then wake
    ./fake_device.py http://homeassistant.local:8123          wake again

Press Pair on the device's page in Home Assistant before using --pair. The token
is kept in .fake_device.json, so later runs behave like the same device. It
checks every rule of the protocol that would break a real screen. Like the real
device, it doesn't verify TLS certificates.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import ssl
import struct
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPSHandler, Request, build_opener

MAC = "02:00:00:FA:4E:01"  # Locally administered, so never a real device's.
FIRMWARE = "0.0.0-fake"
TIMEOUT = 15
STATE = Path(__file__).parent / ".fake_device.json"

failures = 0


def check(ok: bool, what: str) -> None:
    global failures
    failures += not ok
    print(f"  {'ok  ' if ok else 'FAIL'} {what}")


class Client:
    def __init__(self, base: str, address: str | None) -> None:
        self.base = base
        self.host = urlsplit(base).netloc
        self.address = address
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        self.opener = build_opener(HTTPSHandler(context=context))

    def call(self, url: str, headers: dict[str, str], body: bytes | None = None):
        """Return (status, headers, body)."""
        parts = urlsplit(url)
        if self.address and parts.netloc == self.host:
            # Go to --address, but ask for the real host name.
            port = f":{parts.port}" if parts.port else ""
            url = urlunsplit(parts._replace(netloc=self.address + port))
            headers = {**headers, "Host": self.host}
        started = time.monotonic()
        try:
            with self.opener.open(Request(url, body, headers), timeout=TIMEOUT) as answer:
                result = answer.status, answer.headers, answer.read()
        except HTTPError as error:
            result = error.code, error.headers, error.read()
        except URLError as error:
            sys.exit(f"Can't reach {url}: {error.reason}")
        print(f"  HTTP {result[0]} in {time.monotonic() - started:.2f} s")
        return result


def pair(client: Client) -> str:
    print("GET /api/setup")
    status, _, body = client.call(
        f"{client.base}/api/setup",
        {
            "ID": MAC,
            "Content-Type": "application/json",
            "FW-Version": FIRMWARE,
            "Model": "og",
            "Width": "800",
            "Height": "480",
            "RSSI": "-55",
        },
    )
    if status == 404:
        sys.exit("Pairing is closed. Press Pair on the device page, then try again.")
    check(status == 200, "answers 200")
    data = json.loads(body)
    check(data.get("status") == 200, "status is 200")
    check(bool(data.get("api_key")), "api_key is present")
    check(data.get("image_url") == "", "image_url is empty")
    STATE.unlink(missing_ok=True)
    STATE.touch(mode=0o600)
    STATE.write_text(json.dumps({"base": client.base, "token": data["api_key"]}))
    return data["api_key"]


def display(client: Client, token: str) -> dict:
    print("GET /api/display")
    status, _, body = client.call(
        f"{client.base}/api/display",
        {
            "ID": MAC,
            "Access-Token": token,
            "Content-Type": "application/json",
            "Battery-Voltage": "4.05",
            "RSSI": "-55",
            "FW-Version": FIRMWARE,
            "Model": "og",
            "Refresh-Rate": "1800",
            "Wake-Time": "12",
            "Image-Cached": "false",
            "Reset-Reason": "timer",
            "Width": "800",
            "Height": "480",
        },
    )
    if status == 401:
        sys.exit("The server doesn't know this device. Pair it again with --pair.")
    if status != 200:
        sys.exit(f"The server has nothing to show: {body[:200]!r}")
    data = json.loads(body)
    check(data.get("status") == 0, "status is 0")
    check(data.get("reset_firmware") is False, "reset_firmware is false")
    check(data.get("update_firmware") is False, "update_firmware is false")
    rate = data.get("refresh_rate")
    check(type(rate) is int and rate >= 300, f"refresh_rate is at least 300 ({rate})")
    name = data.get("filename", "")
    check(0 < len(name) <= 31, f"filename has 1 to 31 characters ({len(name)})")
    if type(rate) is int:
        print(f"  next check-in: {time.strftime('%H:%M', time.localtime(time.time() + rate))}")
    return data


def image(client: Client, token: str, url: str, output: Path) -> None:
    print("GET image")
    status, headers, body = client.call(url, {"ID": MAC, "Access-Token": token})
    check(status == 200, "answers 200")
    check(headers.get("Content-Type") == "image/png", "Content-Type is exactly image/png")
    check(len(body) < 90_000, f"is under 90,000 bytes ({len(body)})")
    is_png = body[:8] == b"\x89PNG\r\n\x1a\n" and len(body) > 26
    check(is_png, "is a PNG")
    if is_png:
        width, height, depth, color = struct.unpack(">IIBB", body[16:26])
        check((width, height) == (800, 480), f"is 800x480 ({width}x{height})")
        check((depth, color) == (2, 0), "is 2-bit grayscale")
        output.write_bytes(body)
        print(f"  saved to {output}")


def log(client: Client, token: str) -> None:
    print("POST /api/log")
    entry = {
        "created_at": int(time.time()),
        "id": 1,
        "level": "warn",
        "message": "Hello from fake_device.py",
        "battery_voltage": 4.05,
        "firmware_version": FIRMWARE,
    }
    status, _, _ = client.call(
        f"{client.base}/api/log",
        {
            "ID": MAC,
            "Accept": "application/json, */*",
            "Access-Token": token,
            "Content-Type": "application/json",
        },
        json.dumps({"logs": [entry]}).encode(),
    )
    check(status == 204, "answers 204")


def strangers(client: Client) -> None:
    print("GET /api/display with a wrong token")
    status, _, _ = client.call(f"{client.base}/api/display", {"ID": MAC, "Access-Token": "wrong"})
    check(status == 401, "answers 401")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("server", help="address without a trailing slash")
    parser.add_argument("--pair", action="store_true", help="pair before the wake")
    parser.add_argument("--address", help="connect to this IP instead of resolving the host")
    parser.add_argument("--output", type=Path, default=Path("fake_device.png"))
    args = parser.parse_args()
    if not re.fullmatch(r"https?://[^/]+", args.server):
        parser.error("the address must look like https://host, with no trailing slash")

    client = Client(args.server, args.address)
    if args.pair:
        token = pair(client)
    else:
        state = json.loads(STATE.read_text()) if STATE.exists() else {}
        if state.get("base") != args.server:
            sys.exit("Not paired with this server yet. Use --pair.")
        token = state["token"]
    data = display(client, token)
    url = data.get("image_url", "")
    check(url.startswith(f"{args.server}/api/"), "image_url is on the same server")
    image(client, token, url, args.output)
    log(client, token)
    strangers(client)
    print("All good" if not failures else f"{failures} checks failed")
    sys.exit(bool(failures))


if __name__ == "__main__":
    main()
