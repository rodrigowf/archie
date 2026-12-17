#!/usr/bin/env python3
"""Usage: device_keys.py {list|new-code|revoke|prune} [...]
Description: Manage the devices allowed in through Archie's public (non-tailnet) door.

Two kinds of credential share one registry (``context/secrets/devices.json``):

* **a client certificate** — the primary one, issued by ``archie_pki.py device``.
  Caddy verifies it during the TLS handshake, so a client without one never
  reaches HTTP at all.
* **a bearer token** — the fallback, obtained by redeeming a one-shot enrolment
  code created here. For clients that cannot present a certificate cleanly.

Either way the registry stores only a **hash**, and either way ``revoke`` takes
effect on the next request: the gate re-reads the file when its mtime changes,
so there is no Caddy reload and no cache to wait out.

``new-code`` prints a twelve-character code and the URL to open on the device.
The code dies in fifteen minutes and can be redeemed exactly once — if someone
beats you to it, your own enrolment fails and you know the code leaked.

This script is on the orchestrator's ``run_script`` allowlist, so a replacement
code can be asked for by voice when a device loses its cookie.
"""

from __future__ import annotations

import argparse
import os
import secrets
import sys
from datetime import datetime, timedelta, timezone

# `context/scripts/run.sh` puts `backend/` on PYTHONPATH; the registry lives
# with the gate that enforces it (api/public_gate.py).
from api.public_gate import registry, sha256_hex

#: Crockford-ish: no I, L, O, U — they get misread off a screen and this is
#: typed on an iPad with an on-screen keyboard.
ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CODE_LENGTH = 12
CODE_MINUTES = 15


def public_url() -> str:
    """Where the enrolment link points.

    Read from the server certificate's first IP (or DNS) subjectAltName rather than hardcoded:
    this file is in the public repository, and the certificate already *is* the statement of
    what address the public door answers on. `ARCHIE_PUBLIC_URL` overrides.
    """
    override = os.environ.get("ARCHIE_PUBLIC_URL", "").strip()
    if override:
        return override.rstrip("/")
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives.serialization import Encoding  # noqa: F401

        cert = x509.load_pem_x509_certificate(
            (registry.path.parent / "pki" / "server.crt.pem").read_bytes()
        )
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        hosts = [str(ip) for ip in san.get_values_for_type(x509.IPAddress)]
        hosts += san.get_values_for_type(x509.DNSName)
        if hosts:
            return f"https://{hosts[0]}"
    except Exception:
        pass
    return "https://<the server's public address>"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _make_code() -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))


def cmd_list(_args: argparse.Namespace) -> int:
    data = registry.snapshot()
    devices = sorted(data["devices"], key=lambda d: d["name"])
    if not devices:
        print("No devices provisioned.")
    else:
        print(f"{'NAME':<18} {'CREDENTIAL':<12} {'STATUS':<9} {'LAST SEEN':<21} LAST IP")
        for d in devices:
            kind = "certificate" if d.get("cert_fingerprint") else "token"
            status = "revoked" if d.get("revoked") else "active"
            print(
                f"{d['name']:<18} {kind:<12} {status:<9} "
                f"{str(d.get('last_seen') or '—'):<21} {d.get('last_ip') or '—'}"
            )

    pending = [
        c for c in data["enrollment_codes"]
        if not c.get("used") and datetime.fromisoformat(c["expires"]) > _now()
    ]
    if pending:
        print(f"\n{len(pending)} unredeemed code(s) still live:")
        for c in pending:
            left = datetime.fromisoformat(c["expires"]) - _now()
            print(f"  {c['name']}  expires in {int(left.total_seconds() // 60)} min")
    return 0


def cmd_new_code(args: argparse.Namespace) -> int:
    data = registry.snapshot()
    active = [d for d in data["devices"] if d["name"] == args.name and not d.get("revoked")]
    if active and not args.replace:
        kind = "certificate" if active[0].get("cert_fingerprint") else "token"
        sys.exit(
            f"{args.name!r} is already provisioned (via {kind}).\n"
            "Pass --replace to issue a code anyway; redeeming it will supersede "
            "the existing credential."
        )

    code = _make_code()
    expires = _now() + timedelta(minutes=args.minutes)
    # Any earlier unredeemed code for this device is dead the moment a new one
    # is minted — otherwise "I'll just make another" quietly leaves live codes
    # scattered behind.
    data["enrollment_codes"] = [
        c for c in data["enrollment_codes"]
        if c["name"] != args.name or c.get("used")
    ]
    data["enrollment_codes"].append({
        "name": args.name,
        "code_sha256": sha256_hex(code),
        "expires": expires.isoformat(timespec="seconds"),
        "used": None,
    })
    registry.save(data)

    pretty = "-".join(code[i:i + 4] for i in range(0, len(code), 4))
    print(f"Enrolment code for {args.name}:  {pretty}")
    print(f"Open on the device:  {args.url or public_url()}/enroll#{code}")
    print(f"\nSingle use, expires in {args.minutes} minutes "
          f"({expires:%H:%M} UTC). If it is refused as already used, it leaked.")
    return 0


def cmd_revoke(args: argparse.Namespace) -> int:
    data = registry.snapshot()
    hits = [d for d in data["devices"] if d["name"] == args.name and not d.get("revoked")]
    if not hits:
        sys.exit(f"No active device named {args.name!r}. Try: device_keys.py list")
    for d in hits:
        d["revoked"] = _now().isoformat(timespec="seconds")
    # Kill any outstanding code too, or the device re-enrols itself.
    for c in data["enrollment_codes"]:
        if c["name"] == args.name and not c.get("used"):
            c["used"] = "revoked"
    registry.save(data)
    print(f"Revoked {args.name}. Effective on its next request — no reload needed.")
    if hits[0].get("cert_fingerprint"):
        print("Its certificate file is still in context/secrets/pki/devices/ but the")
        print("gate will now refuse it. Delete the .p12 if the device is gone for good.")
    return 0


def cmd_prune(_args: argparse.Namespace) -> int:
    data = registry.snapshot()
    before = len(data["enrollment_codes"])
    data["enrollment_codes"] = [
        c for c in data["enrollment_codes"]
        if not c.get("used") and datetime.fromisoformat(c["expires"]) > _now()
    ]
    registry.save(data)
    print(f"Removed {before - len(data['enrollment_codes'])} spent or expired code(s).")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="show provisioned devices and live codes").set_defaults(fn=cmd_list)

    p = sub.add_parser("new-code", help="mint a one-shot enrolment code")
    p.add_argument("name", help="device name, e.g. ipad-mini-2")
    p.add_argument("--minutes", type=int, default=CODE_MINUTES)
    p.add_argument("--url", default=None, help="default: from the server certificate")
    p.add_argument("--replace", action="store_true", help="device is already provisioned")
    p.set_defaults(fn=cmd_new_code)

    p = sub.add_parser("revoke", help="revoke a device")
    p.add_argument("name")
    p.set_defaults(fn=cmd_revoke)

    sub.add_parser("prune", help="drop spent and expired codes").set_defaults(fn=cmd_prune)

    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
