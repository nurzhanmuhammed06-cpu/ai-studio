"""Remote desktops of KARA's machines in the web app («Машины»): the owner sees the screen of the Windows VM on
Azure, of the Linux desktop on the A1 server and of the AWS server, and works with mouse and keyboard there.

How: Apache Guacamole (two containers, profile `desktop` in docker-compose.yml) turns RDP/VNC into a web page.
KARA's web server proxies it under /desk/ (same origin, same login), so Guacamole is never published on its own.
Guacamole has no users and no passwords of its own: for each opening KARA hands it a short-lived, signed and
encrypted description of ONE connection (the guacamole-auth-json extension, key GUAC_JSON_KEY known only to
KARA and Guacamole). Passwords of the machines stay in the server's .env (/setenv) and never reach the browser in
plain text. Desktops open over Tailscale (a direct peer 100.64.0.0/10 or the server itself); over the public domain
only after a second key: a one-time code KARA sends to the owner's Telegram unlocks that browser for 12 hours.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import time
from dataclasses import dataclass, field

TAILNET = ipaddress.ip_network("100.64.0.0/10")
OPEN_TTL_S = 120  # the encrypted ticket only has to survive the page load; the session itself lives on


@dataclass
class Desktop:
    id: str
    name: str
    os: str            # windows | linux
    protocol: str      # rdp | vnc
    host: str
    port: int
    username: str = ""
    password: str = field(default="", repr=False)
    note: str = ""
    vm: bool = False   # the Azure VM: can be switched on from the web app
    missing: list[str] = field(default_factory=list)  # what the owner still has to set (names only)

    def public(self) -> dict:
        return {"id": self.id, "name": self.name, "os": self.os, "protocol": self.protocol, "note": self.note,
                "vm": self.vm, "missing": self.missing, "ready": not self.missing}


def machines(st) -> list[Desktop]:
    """The desktops KARA knows about, from the settings. A desktop whose pieces are missing is still listed, with
    the names of the settings it needs (never their values)."""
    g = lambda n: str(getattr(st, n, "") or "")  # noqa: E731
    out: list[Desktop] = []
    win_host = g("win_rdp_host")
    w = Desktop("windows", "Windows · Azure", "windows", "rdp", win_host, int(g("win_rdp_port") or 3389),
                g("win_rdp_user"), g("win_rdp_password"), "Unity, Blender, GIMP; рабочий KARA",
                vm=bool(g("azure_vm_relay_url") or g("azure_client_secret")))
    w.missing = [n.upper() for n in ("win_rdp_host", "win_rdp_user", "win_rdp_password") if not g(n)]
    out.append(w)
    vnc = g("desktop_vnc_password")
    a1 = Desktop("a1", "Linux · сервер KARA", "linux", "vnc", g("desktop_host") or "desktop", 5901,
                 password=vnc, note="Рабочий стол с браузером на сервере A1")
    a1.missing = [] if vnc else ["DESKTOP_VNC_PASSWORD"]
    out.append(a1)
    if g("aws_desktop_host"):
        aws = Desktop("aws", "Linux · AWS", "linux", "vnc", g("aws_desktop_host"), 5901,
                      password=g("aws_desktop_vnc_password") or vnc, note="Запасной сервер (бонусы AWS)")
        aws.missing = [] if aws.password else ["AWS_DESKTOP_VNC_PASSWORD"]
        out.append(aws)
    return out


def find(st, did: str) -> Desktop | None:
    return next((d for d in machines(st) if d.id == did), None)


def connection(d: Desktop) -> dict:
    """Guacamole parameters of one connection."""
    p = {"hostname": d.host, "port": str(d.port), "password": d.password, "resize-method": "display-update",
         "enable-audio": "false", "clipboard-encoding": "UTF-8"}
    if d.protocol == "rdp":
        p.update({"username": d.username, "security": "any", "ignore-cert": "true", "enable-wallpaper": "false",
                  "server-layout": "en-us-qwerty", "enable-font-smoothing": "true"})
    else:
        p.update({"color-depth": "24", "cursor": "local"})
    return {"protocol": d.protocol, "parameters": p}


def ticket(d: Desktop, key_hex: str, now: float | None = None, ttl: float = OPEN_TTL_S) -> str:
    """guacamole-auth-json data: HMAC-SHA256 signature + JSON, AES-128-CBC with a zero IV, base64."""
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    key = bytes.fromhex(key_hex)
    if len(key) != 16:
        raise ValueError("GUAC_JSON_KEY must be 32 hex characters")
    body = json.dumps({"username": "owner", "expires": int(((now or time.time()) + ttl) * 1000),
                       # the connection's name must be Latin-1: Guacamole's page passes it through btoa()
                       "connections": {d.id: connection(d)}}).encode()
    signed = hmac.new(key, body, hashlib.sha256).digest() + body
    padder = padding.PKCS7(128).padder()
    data = padder.update(signed) + padder.finalize()
    enc = Cipher(algorithms.AES(key), modes.CBC(b"\0" * 16)).encryptor()
    return base64.b64encode(enc.update(data) + enc.finalize()).decode()


def read_ticket(data: str, key_hex: str) -> dict:
    """The inverse of ticket(), with the signature checked (what Guacamole does; used by the tests)."""
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    key = bytes.fromhex(key_hex)
    dec = Cipher(algorithms.AES(key), modes.CBC(b"\0" * 16)).decryptor()
    raw = dec.update(base64.b64decode(data)) + dec.finalize()
    unpad = padding.PKCS7(128).unpadder()
    raw = unpad.update(raw) + unpad.finalize()
    sig, body = raw[:32], raw[32:]
    if not hmac.compare_digest(sig, hmac.new(key, body, hashlib.sha256).digest()):
        raise ValueError("bad signature")
    return json.loads(body)


def from_tailnet(remote: str | None) -> bool:
    """A direct Tailscale peer or the server itself (not the public domain's proxy)."""
    try:
        addr = ipaddress.ip_address(remote or "")
    except ValueError:
        return False
    return addr in TAILNET or addr.is_loopback


async def reachable(host: str, port: int, timeout: float = 2.0) -> bool:
    if not host:
        return False
    try:
        _r, w = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    except (OSError, asyncio.TimeoutError):
        return False
    w.close()
    try:
        await w.wait_closed()
    except OSError:
        pass
    return True


_SEEN: dict[tuple[str, int], tuple[float, bool]] = {}
CHECK_EVERY_S = 60


async def reachable_cached(host: str, port: int) -> bool:
    """reachable(), at most once a minute per machine: each check is a connection without a password, and VNC
    servers count those (TigerVNC blacklisted the gateway after five, 05.12)."""
    now = time.time()
    seen = _SEEN.get((host, port))
    if seen and now - seen[0] < CHECK_EVERY_S:
        return seen[1]
    up = await reachable(host, port)
    _SEEN[(host, port)] = (now, up)
    return up
