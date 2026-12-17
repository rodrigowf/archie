"""The public (non-tailnet) door: who may come in when the request arrives from the internet.

Archie's server answers on two paths that reach the *same* backend process:

* **the tailnet** — ``tailscale serve`` on ``100.86.231.32:443`` → ``127.0.0.1:8765``.
  Unchanged, unauthenticated, exactly as it has always been.
* **the internet** — Caddy on the Lightsail static IP → ``127.0.0.1:8765``, for the
  devices that cannot run Tailscale (iPad mini 2 on iOS 12, Galaxy A300M on
  Android 5.0.2).

Both arrive from loopback, so the socket's peer address tells us nothing. The
discriminator is instead a header that **only Caddy can set**: its reverse-proxy
block deletes any client-supplied ``X-Archie-Public`` and then stamps its own.
Because Caddy is the only listener on the public port, "this request came from
the internet" is a fact about which door it walked through rather than an
inference from something a client controls.

The primary credential is a **client certificate** (see
``shared/scripts/archie_pki.py``). Caddy is configured ``require_and_verify``
against Archie's private CA, so a client without one fails the TLS handshake and
never reaches HTTP at all — there is no login page to discover and nothing to
brute-force. Caddy passes the verified certificate's SHA-256 fingerprint in
``X-Archie-Client-Cert``; this module decides whether *that specific device* is
still allowed, which is what makes revocation instant and reload-free.

A second credential exists as a fallback, for the case where Safari 12 turns out
to handle client-certificate selection badly: a per-device bearer token obtained
through one-shot enrolment (``api/routes/public.py``). It is the same registry
and the same revocation path.

Two properties worth preserving if you touch this:

* **Private requests are not inspected.** No cookie, no header, no behaviour
  change for the phone, TV and laptop on the tailnet.
* **It fails closed in both directions.** When the public door is switched off
  (``ARCHIE_PUBLIC_ACCESS`` unset), a request *carrying* the public marker is
  refused rather than waved through — with no public listener, that header can
  only be a forgery.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import orjson
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from utils.paths import PROJECT_ROOT

logger = logging.getLogger(__name__)

ENABLE_VAR = "ARCHIE_PUBLIC_ACCESS"
PUBLIC_HEADER = "x-archie-public"
CERT_HEADER = "x-archie-client-cert"
FORWARDED_FOR = "x-forwarded-for"
COOKIE_NAME = "archie_device"

REGISTRY_PATH = PROJECT_ROOT / "context" / "secrets" / "devices.json"

#: Reachable from the internet without a credential — the enrolment flow itself.
#: Deliberately tiny. Everything else requires a device.
OPEN_PATHS = frozenset({"/enroll", "/api/public/enroll"})

#: ``last_seen`` is bookkeeping, not security; writing the registry on every
#: request would be absurd. Flush at most this often.
LAST_SEEN_FLUSH_SECONDS = 60


def public_access_enabled() -> bool:
    return os.environ.get(ENABLE_VAR, "").strip().lower() in {"1", "true", "yes", "on"}


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DeviceRegistry:
    """``context/secrets/devices.json`` — the list of provisioned devices.

    Credentials are stored **hashed**: the file is a record of who may connect,
    not a key ring. Re-read whenever the file changes on disk, so ``archie_pki.py
    revoke`` and the enrolment endpoint both take effect without a restart (and
    so an edit arriving from the laptop over context-sync does too).
    """

    def __init__(self, path: Path = REGISTRY_PATH) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._data: dict = {"devices": [], "enrollment_codes": []}
        self._mtime: float | None = None
        self._pending_last_seen: dict[str, tuple[str, str]] = {}
        self._last_flush = 0.0

    # ----------------------------------------------------------------- loading

    def _reload_if_changed(self) -> None:
        try:
            mtime = self.path.stat().st_mtime
        except FileNotFoundError:
            self._data = {"devices": [], "enrollment_codes": []}
            self._mtime = None
            return
        if mtime == self._mtime:
            return
        try:
            data = json.loads(self.path.read_text())
        except (OSError, json.JSONDecodeError):
            # A malformed registry must not fail *open*: keep whatever we last
            # parsed successfully and shout about it.
            logger.exception("device registry unreadable: %s", self.path)
            return
        data.setdefault("devices", [])
        data.setdefault("enrollment_codes", [])
        self._data = data
        self._mtime = mtime

    def snapshot(self) -> dict:
        with self._lock:
            self._reload_if_changed()
            return json.loads(json.dumps(self._data))

    def save(self, data: dict) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
            tmp.chmod(0o600)
            tmp.replace(self.path)
            self._data = data
            self._mtime = self.path.stat().st_mtime

    # ------------------------------------------------------------------ lookup

    def _active(self) -> list[dict]:
        self._reload_if_changed()
        return [d for d in self._data["devices"] if not d.get("revoked")]

    def by_certificate(self, fingerprint: str) -> dict | None:
        """Active device presenting this certificate fingerprint, if any."""
        want = fingerprint.strip().lower()
        if not want:
            return None
        with self._lock:
            for d in self._active():
                known = (d.get("cert_fingerprint") or "").lower()
                if known and hmac.compare_digest(known, want):
                    return dict(d)
        return None

    def by_token(self, token: str) -> dict | None:
        """Active device holding this bearer token (compared as a hash)."""
        if not token:
            return None
        digest = sha256_hex(token)
        with self._lock:
            for d in self._active():
                known = (d.get("token_sha256") or "").lower()
                if known and hmac.compare_digest(known, digest):
                    return dict(d)
        return None

    # -------------------------------------------------------------- last_seen

    def note_seen(self, name: str, client_ip: str) -> None:
        """Record that a device connected. Batched — see LAST_SEEN_FLUSH_SECONDS."""
        with self._lock:
            self._pending_last_seen[name] = (_now_iso(), client_ip)
            if time.monotonic() - self._last_flush < LAST_SEEN_FLUSH_SECONDS:
                return
            self._last_flush = time.monotonic()
            pending, self._pending_last_seen = self._pending_last_seen, {}
            self._reload_if_changed()
            data = json.loads(json.dumps(self._data))
        for device in data["devices"]:
            if device["name"] in pending:
                device["last_seen"], device["last_ip"] = pending[device["name"]]
        try:
            self.save(data)
        except OSError:
            logger.warning("could not persist last_seen", exc_info=True)


registry = DeviceRegistry()


def client_ip(headers: Headers) -> str:
    """Caller's address as Caddy saw it. Only meaningful on the public path,
    where Caddy sets ``X-Forwarded-For`` itself; used for logs, never for access."""
    forwarded = headers.get(FORWARDED_FOR, "")
    return forwarded.split(",")[0].strip() if forwarded else ""


def _cookie_token(headers: Headers) -> str:
    raw = headers.get("cookie", "")
    for part in raw.split(";"):
        name, _, value = part.strip().partition("=")
        if name == COOKIE_NAME:
            return value
    return ""


def bearer_token(headers: Headers) -> str:
    """Device token from ``Authorization: Bearer`` (native apps) or the cookie (browsers)."""
    auth = headers.get("authorization", "")
    scheme, _, value = auth.partition(" ")
    if scheme.lower() == "bearer" and value.strip():
        return value.strip()
    return _cookie_token(headers)


def identify(headers: Headers) -> dict | None:
    """The device behind a public request, or ``None`` to refuse it."""
    device = registry.by_certificate(headers.get(CERT_HEADER, ""))
    if device is None:
        device = registry.by_token(bearer_token(headers))
    return device


class PublicAccessMiddleware:
    """Outermost middleware: gates requests that arrived through the public door.

    Added **last** in ``create_app`` so it runs **first** — in front of the origin
    guard, CORS, every route and every static mount.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        if headers.get(PUBLIC_HEADER, "") != "1":
            # Tailnet, loopback, LAN: untouched.
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")

        if not public_access_enabled():
            # No public listener exists, so nothing can legitimately carry the
            # marker. Refuse rather than fall through to the private path.
            await self._refuse(
                scope, receive, send,
                "public access is disabled on this server",
                log=f"forged {PUBLIC_HEADER} while public access is off",
            )
            return

        if path in OPEN_PATHS:
            await self.app(scope, receive, send)
            return

        device = identify(headers)
        if device is None:
            await self._refuse(
                scope, receive, send,
                "this device is not authorised",
                log="unrecognised device",
            )
            return

        registry.note_seen(device["name"], client_ip(headers))
        scope.setdefault("state", {})["archie_device"] = device["name"]
        await self.app(scope, receive, send)

    async def _refuse(
        self, scope: Scope, receive: Receive, send: Send, detail: str, *, log: str
    ) -> None:
        headers = Headers(scope=scope)
        logger.warning(
            "public door refused %s %s from %s: %s",
            scope.get("method", "WS"), scope.get("path", ""), client_ip(headers) or "?", log,
        )
        if scope["type"] == "websocket":
            if (await receive())["type"] == "websocket.connect":
                await send({"type": "websocket.close", "code": 1008, "reason": detail})
            return
        body = orjson.dumps({"detail": detail})
        await send({
            "type": "http.response.start",
            "status": 401,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"cache-control", b"no-store"),
            ],
        })
        await send({"type": "http.response.body", "body": body})
