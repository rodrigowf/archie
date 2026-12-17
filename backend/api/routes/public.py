"""One-shot device enrolment for the public (non-tailnet) door.

This is the **fallback** credential path. The primary one is a client
certificate, which never passes through here at all: Caddy verifies it during
the TLS handshake and ``api/public_gate.py`` matches its fingerprint against the
registry. Enrolment exists for clients that cannot present a client certificate
cleanly — most likely Safari 12 on the iPad mini 2, if it turns out to nag about
certificate selection.

The design point is that **the thing which travels is nearly worthless**. The
256-bit device token is unguessable, so the only realistic way to lose it is for
it to leak while being moved onto a device — typed, pasted into a chat, left in
a note. So the token is never moved: an enrolment *code* is, and that code is

* **short** — twelve characters, because it gets typed on an iPad with an
  on-screen keyboard,
* **single-use** — redeeming it mints the token and burns the code, and
* **short-lived** — fifteen minutes.

A code found later in a chat log is therefore useless. Better still, the scheme
is *tamper-evident*: if someone redeems your code before you do, your own
enrolment fails, and you know immediately. A long-lived shared secret would have
been used silently.

Codes are minted by ``shared/scripts/device_keys.py`` (also on the orchestrator's
``run_script`` allowlist, so a replacement can be asked for by voice). Only
hashes are stored, in the same ``context/secrets/devices.json`` registry the
certificate path uses, so revocation is one mechanism for both.
"""

from __future__ import annotations

import logging
import secrets
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from ..public_gate import COOKIE_NAME, client_ip, registry, sha256_hex

logger = logging.getLogger(__name__)
router = APIRouter(tags=["public"])

TOKEN_BYTES = 32
COOKIE_MAX_AGE = 10 * 365 * 24 * 3600

#: Codes are 60 bits and die in fifteen minutes, but an open endpoint still gets
#: a limiter — both to make guessing hopeless and to make an attempt *visible*
#: in the logs.
RATE_LIMIT_ATTEMPTS = 10
RATE_LIMIT_WINDOW = 15 * 60

_attempts: dict[str, list[float]] = {}


def _rate_limited(ip: str) -> bool:
    now = time.monotonic()
    hits = [t for t in _attempts.get(ip, []) if now - t < RATE_LIMIT_WINDOW]
    hits.append(now)
    _attempts[ip] = hits
    return len(hits) > RATE_LIMIT_ATTEMPTS


class EnrollRequest(BaseModel):
    code: str


_PAGE = """<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Authorise this device</title>
<style>
 body{font:16px/1.5 -apple-system,system-ui,sans-serif;max-width:30em;margin:4em auto;padding:0 1.5em;color:#222}
 h1{font-size:1.3em} code{background:#f2f2f2;padding:.1em .3em;border-radius:3px}
 .err{color:#b00} .ok{color:#070}
</style></head><body>
<h1>Authorise this device</h1>
<p id="msg">Checking&hellip;</p>
<script>
// The code arrives in the URL fragment, which browsers never send to the
// server and which stays out of access logs and the Referer header.
(function () {
  var msg = document.getElementById('msg');
  var code = (location.hash || '').replace(/^#/, '').trim();
  if (!code) { msg.className = 'err'; msg.textContent = 'No enrolment code in the link.'; return; }
  var xhr = new XMLHttpRequest();
  xhr.open('POST', '/api/public/enroll', true);
  xhr.setRequestHeader('Content-Type', 'application/json');
  xhr.onreadystatechange = function () {
    if (xhr.readyState !== 4) return;
    if (xhr.status === 200) {
      msg.className = 'ok';
      msg.textContent = 'Done. Opening Archie\\u2026';
      location.replace('/');
    } else {
      var detail = 'Enrolment failed.';
      try { detail = JSON.parse(xhr.responseText).detail || detail; } catch (e) {}
      msg.className = 'err';
      msg.textContent = detail;
    }
  };
  xhr.send(JSON.stringify({ code: code }));
  // Drop the code from the address bar and history straight away.
  history.replaceState(null, '', location.pathname);
})();
</script>
</body></html>
"""


@router.get("/enroll", response_class=HTMLResponse)
async def enroll_page() -> HTMLResponse:
    """Tiny page that reads the code out of the fragment and redeems it.

    Deliberately plain ES5 with ``XMLHttpRequest``: it has to run on Safari 12.
    """
    return HTMLResponse(_PAGE, headers={"cache-control": "no-store"})


@router.post("/api/public/enroll")
async def enroll(body: EnrollRequest, request: Request, response: Response) -> Response:
    ip = client_ip(request.headers) or (request.client.host if request.client else "?")

    if _rate_limited(ip):
        logger.warning("enrolment rate-limited for %s", ip)
        return JSONResponse({"detail": "Too many attempts. Try again later."}, status_code=429)

    code = body.code.strip().upper().replace("-", "")
    if not code:
        return JSONResponse({"detail": "No enrolment code given."}, status_code=400)

    data = registry.snapshot()
    digest = sha256_hex(code)
    now = datetime.now(timezone.utc)

    match = None
    for entry in data["enrollment_codes"]:
        if secrets.compare_digest(entry.get("code_sha256", ""), digest):
            match = entry
            break

    if match is None:
        logger.warning("enrolment refused for %s: unknown code", ip)
        return JSONResponse({"detail": "That code is not valid."}, status_code=401)

    if match.get("used"):
        # The loud case: a burnt code being presented again means either a
        # double-tap or that the code leaked. Worth finding in the log.
        logger.error("enrolment refused for %s: code for %r already redeemed at %s",
                     ip, match.get("name"), match.get("used"))
        return JSONResponse({"detail": "That code has already been used."}, status_code=401)

    if datetime.fromisoformat(match["expires"]) < now:
        logger.warning("enrolment refused for %s: code for %r expired", ip, match.get("name"))
        return JSONResponse({"detail": "That code has expired."}, status_code=401)

    token = secrets.token_urlsafe(TOKEN_BYTES)
    match["used"] = now.isoformat(timespec="seconds")

    # A device may legitimately hold both credentials — the iPad presents its
    # certificate on the HTTP/2 connection REST uses, but WebKit does not
    # present one on the separate connection it opens for the WebSocket, so
    # that half falls back to this token. Enrolling must not quietly discard
    # the certificate it already had.
    previous = next((d for d in data["devices"] if d["name"] == match["name"]), {})
    data["devices"] = [d for d in data["devices"] if d["name"] != match["name"]]
    data["devices"].append({
        "name": match["name"],
        "token_sha256": sha256_hex(token),
        "cert_fingerprint": previous.get("cert_fingerprint"),
        "created": previous.get("created") or now.isoformat(timespec="seconds"),
        "revoked": None,
        "last_seen": now.isoformat(timespec="seconds"),
        "last_ip": ip,
    })
    registry.save(data)
    logger.info("enrolled device %r from %s", match["name"], ip)

    response = JSONResponse({"device": match["name"]}, headers={"cache-control": "no-store"})
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=COOKIE_MAX_AGE,
        httponly=True,   # also keeps Safari's ITP from capping it to 7 days
        secure=True,
        samesite="lax",
        path="/",
    )
    return response
