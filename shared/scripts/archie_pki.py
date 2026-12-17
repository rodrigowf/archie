#!/usr/bin/env python3
"""Usage: archie_pki.py {init-ca|server|device|list|revoke|export-caddy} [...]
Description: Archie's private certificate authority for the public (non-tailnet) door.

The 24/7 server is reachable two ways: over the tailnet (`tailscale serve`, a real
Let's Encrypt certificate) and — for devices that cannot run Tailscale — straight
over the internet on the Lightsail static IP. The public door uses *our own* CA
rather than a public one, which buys three things:

  * **No domain name.** Public CAs issue for names; our CA is happy to issue for
    an IP address directly, so there is nothing to register, no DNS, no ACME, and
    port 80 stays shut.
  * **Ancient devices work.** The iPad mini 2 (iOS 12) and the Galaxy A300M
    (Android 5.0.2) predate ISRG Root X1, so a Let's Encrypt chain is untrusted
    on the A300M no matter what we do. They trust *this* CA because we install it.
  * **Nothing is published.** A publicly-issued certificate lands in Certificate
    Transparency logs within minutes and the endpoint becomes permanently
    enumerable. A private CA publishes nothing.

The cost is that only devices we provision can connect at all — which is exactly
the access model Rodrigo asked for ("only the devices that are authorized by me").

Client certificates are the credential. Caddy is configured to *require and
verify* them, so a client without one fails the TLS handshake and never reaches
HTTP: no login page to find, nothing to brute-force. Revocation is not done with
a CRL (Caddy's support varies by version) — Caddy only enforces "signed by our
CA", and `backend/api/public_gate.py` enforces "this specific certificate is
still allowed" by fingerprint, so revoking is instant and needs no reload.

Everything lives in `context/secrets/pki/`, which is inside the private context
repo: the CA key is therefore versioned and mirrored to the laptop. That is
deliberate (losing it means re-provisioning every device) but it does mean repo
access is equivalent to the ability to mint new device certificates.

Compatibility choices that are not accidental:

  * **RSA, not ECDSA.** Both target devices handle P-256 in principle, but RSA
    2048 is the path every 2014 TLS stack is best tested on, and nothing here is
    performance-sensitive.
  * **Legacy PKCS#12 encryption** (3DES/SHA-1) for the `.p12` bundles. Modern
    `cryptography` defaults to AES-256 + PBKDF2-SHA256, which iOS 12 and
    Android 5 simply cannot open — the import fails with a useless error.
  * **IP in subjectAltName**, never only in the CN. Every stack worth trusting
    has ignored the CN for host matching for a decade.

Server-certificate lifetime defaults to 10 years, which is fine for this fleet.
Apple caps TLS server certificates at 825 days (and 398 for later releases), but
that applies to iOS 13+/macOS 10.15+; the iPad here is iOS 12. If a modern Apple
device ever needs to connect, re-issue with `--days 398`.
"""

from __future__ import annotations

import argparse
import datetime as dt
import ipaddress
import secrets
import sys
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

# The device registry is the backend's (`api/public_gate.py`) — one
# implementation, so the issuing tool and the gate enforcing it cannot drift.
# `context/scripts/run.sh` puts `backend/` on PYTHONPATH.
from api.public_gate import registry

CONTEXT = Path(__file__).resolve().parent.parent.parent / "context"
PKI = CONTEXT / "secrets" / "pki"
DEVICES_DIR = PKI / "devices"

CA_KEY = PKI / "ca.key.pem"
CA_CRT = PKI / "ca.crt.pem"
SERVER_KEY = PKI / "server.key.pem"
SERVER_CRT = PKI / "server.crt.pem"

CA_BITS = 4096
LEAF_BITS = 2048
CA_DAYS = 20 * 365
SERVER_DAYS = 10 * 365
DEVICE_DAYS = 10 * 365

ORG = "Archie"


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _name(common_name: str, unit: str) -> x509.Name:
    return x509.Name([
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, ORG),
        x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, unit),
        x509.NameAttribute(NameOID.COMMON_NAME, common_name),
    ])


def _write(path: Path, data: bytes, *, private: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(0o600 if private else 0o644)


def _load_ca() -> tuple[rsa.RSAPrivateKey, x509.Certificate]:
    if not CA_KEY.exists():
        sys.exit("No CA yet — run:  archie_pki.py init-ca")
    key = serialization.load_pem_private_key(CA_KEY.read_bytes(), password=None)
    return key, x509.load_pem_x509_certificate(CA_CRT.read_bytes())


def _pem(obj) -> bytes:
    return obj.public_bytes(serialization.Encoding.PEM)


def _key_pem(key: rsa.RSAPrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def fingerprint(cert: x509.Certificate) -> str:
    """Lowercase hex SHA-256 of the DER certificate — the same value Caddy's
    `{http.request.tls.client.fingerprint}` placeholder produces."""
    return cert.fingerprint(hashes.SHA256()).hex()


# --------------------------------------------------------------------------- commands


def cmd_init_ca(args: argparse.Namespace) -> int:
    if CA_KEY.exists() and not args.force:
        sys.exit(
            f"CA already exists at {CA_KEY}.\n"
            "Re-creating it invalidates every device certificate already issued "
            "and every trust anchor already installed. Pass --force if you mean it."
        )
    key = rsa.generate_private_key(public_exponent=65537, key_size=CA_BITS)
    subject = _name("Archie Root CA", "Archie PKI")
    now = _now()
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=CA_DAYS))
        # pathlen 0: this CA signs leaves only, never another CA.
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False, content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=True,
                crl_sign=True, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    _write(CA_KEY, _key_pem(key), private=True)
    _write(CA_CRT, _pem(cert), private=False)
    print(f"CA created       {CA_CRT}")
    print(f"  valid until    {cert.not_valid_after_utc:%Y-%m-%d}")
    print(f"  fingerprint    {fingerprint(cert)}")
    print(f"\nPrivate key is {CA_KEY} (mode 600, inside the private context repo).")
    return 0


def _issue(
    subject: x509.Name,
    days: int,
    *,
    eku: list,
    sans: list | None = None,
) -> tuple[rsa.RSAPrivateKey, x509.Certificate]:
    ca_key, ca_cert = _load_ca()
    key = rsa.generate_private_key(public_exponent=65537, key_size=LEAF_BITS)
    now = _now()
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=False, key_encipherment=True,
                data_encipherment=False, key_agreement=False, key_cert_sign=False,
                crl_sign=False, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage(eku), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_cert.public_key()), critical=False
        )
    )
    if sans:
        builder = builder.add_extension(x509.SubjectAlternativeName(sans), critical=False)
    return key, builder.sign(ca_key, hashes.SHA256())


def cmd_server(args: argparse.Namespace) -> int:
    sans: list = []
    for raw in args.ip:
        sans.append(x509.IPAddress(ipaddress.ip_address(raw)))
    for raw in args.dns:
        sans.append(x509.DNSName(raw))
    if not sans:
        sys.exit("Give at least one --ip or --dns: a certificate with no SAN matches nothing.")

    primary = args.ip[0] if args.ip else args.dns[0]
    key, cert = _issue(
        _name(primary, "Archie Server"),
        args.days,
        eku=[ExtendedKeyUsageOID.SERVER_AUTH],
        sans=sans,
    )
    _write(SERVER_KEY, _key_pem(key), private=True)
    _write(SERVER_CRT, _pem(cert) + CA_CRT.read_bytes(), private=False)
    print(f"Server cert      {SERVER_CRT}  (leaf + CA, the chain Caddy serves)")
    print(f"  names          {', '.join(args.ip + args.dns)}")
    print(f"  valid until    {cert.not_valid_after_utc:%Y-%m-%d}")
    if args.days > 825:
        print("\n  Note: >825 days is rejected by iOS 13+/macOS 10.15+. Fine for the")
        print("  iPad mini 2 (iOS 12) and every Android client here. Re-issue with")
        print("  --days 398 if a modern Apple device ever needs to connect.")
    return 0


def cmd_device(args: argparse.Namespace) -> int:
    reg = registry.snapshot()
    if any(
        d["name"] == args.name and not d.get("revoked") and d.get("cert_fingerprint")
        for d in reg["devices"]
    ):
        sys.exit(
            f"{args.name!r} already has an active certificate.\n"
            "Revoke it first:  device_keys.py revoke " + args.name
        )

    key, cert = _issue(
        _name(args.name, "Archie Device"),
        args.days,
        eku=[ExtendedKeyUsageOID.CLIENT_AUTH],
    )
    _, ca_cert = _load_ca()

    crt_path = DEVICES_DIR / f"{args.name}.crt.pem"
    key_path = DEVICES_DIR / f"{args.name}.key.pem"
    p12_path = DEVICES_DIR / f"{args.name}.p12"
    _write(crt_path, _pem(cert), private=False)
    _write(key_path, _key_pem(key), private=True)

    # iOS 12 / Android 5 cannot read the modern AES-256 + PBKDF2-SHA256 default;
    # they need the PKCS#12 encryption that shipped with the last century.
    passphrase = args.password or secrets.token_urlsafe(9)
    legacy = (
        serialization.PrivateFormat.PKCS12.encryption_builder()
        .key_cert_algorithm(pkcs12.PBES.PBESv1SHA1And3KeyTripleDESCBC)
        .hmac_hash(hashes.SHA1())
        .build(passphrase.encode())
    )
    _write(
        p12_path,
        pkcs12.serialize_key_and_certificates(
            args.name.encode(), key, cert, [ca_cert], legacy
        ),
        private=True,
    )

    fp = fingerprint(cert)
    reg["devices"] = [d for d in reg["devices"] if d["name"] != args.name]
    reg["devices"].append({
        "name": args.name,
        "cert_fingerprint": fp,
        "token_sha256": None,
        "created": _now().isoformat(timespec="seconds"),
        "revoked": None,
        "last_seen": None,
        "last_ip": None,
    })
    registry.save(reg)

    print(f"Device cert      {args.name}")
    print(f"  bundle         {p12_path}")
    print(f"  passphrase     {passphrase}")
    print(f"  fingerprint    {fp}")
    print(f"  valid until    {cert.not_valid_after_utc:%Y-%m-%d}")
    print("\nInstall the bundle on the device, then delete nothing here: the .p12 is")
    print("the only copy of that device's private key and lives in the private repo.")
    return 0


_PROFILE = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" \
"http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>PayloadContent</key>
  <array>
    <dict>
      <key>PayloadType</key><string>com.apple.security.root</string>
      <key>PayloadIdentifier</key><string>io.archie.ca</string>
      <key>PayloadUUID</key><string>{ca_uuid}</string>
      <key>PayloadVersion</key><integer>1</integer>
      <key>PayloadDisplayName</key><string>Archie Root CA</string>
      <key>PayloadDescription</key><string>Lets this device verify Archie's server.</string>
      <key>PayloadCertificateFileName</key><string>archie-ca.cer</string>
      <key>PayloadContent</key>
      <data>{ca_b64}</data>
    </dict>
    <dict>
      <key>PayloadType</key><string>com.apple.security.pkcs12</string>
      <key>PayloadIdentifier</key><string>io.archie.identity.{name}</string>
      <key>PayloadUUID</key><string>{id_uuid}</string>
      <key>PayloadVersion</key><integer>1</integer>
      <key>PayloadDisplayName</key><string>Archie device certificate ({name})</string>
      <key>PayloadDescription</key><string>Identifies this device to Archie.</string>
      <key>PayloadCertificateFileName</key><string>{name}.p12</string>
      <key>Password</key><string>{passphrase}</string>
      <key>PayloadContent</key>
      <data>{p12_b64}</data>
    </dict>
  </array>
  <key>PayloadDisplayName</key><string>Archie — {name}</string>
  <key>PayloadIdentifier</key><string>io.archie.profile.{name}</string>
  <key>PayloadDescription</key><string>Archie's CA and this device's certificate.</string>
  <key>PayloadOrganization</key><string>Archie</string>
  <key>PayloadType</key><string>Configuration</string>
  <key>PayloadUUID</key><string>{profile_uuid}</string>
  <key>PayloadVersion</key><integer>1</integer>
  <key>PayloadRemovalDisallowed</key><false/>
</dict>
</plist>
"""


def cmd_ios_profile(args: argparse.Namespace) -> int:
    """Bundle the CA and a device's identity into one installable `.mobileconfig`.

    iOS has no way to import a bare `.p12` for Safari to use as a TLS client identity —
    it has to arrive in a configuration profile. This builds one containing both payloads,
    so installing it is a single tap.
    """
    import base64
    import uuid

    p12_path = DEVICES_DIR / f"{args.name}.p12"
    if not p12_path.exists():
        sys.exit(f"No bundle for {args.name!r} — run:  archie_pki.py device {args.name}")
    if not CA_CRT.exists():
        sys.exit("No CA yet — run:  archie_pki.py init-ca")

    # The root payload wants DER, not PEM.
    ca_der = x509.load_pem_x509_certificate(CA_CRT.read_bytes()).public_bytes(
        serialization.Encoding.DER
    )

    def chunk(raw: bytes) -> str:
        b64 = base64.b64encode(raw).decode()
        return "\n".join(b64[i:i + 64] for i in range(0, len(b64), 64))

    out = PKI / "devices" / f"{args.name}.mobileconfig"
    out.write_text(_PROFILE.format(
        name=args.name,
        passphrase=args.password,
        ca_b64=chunk(ca_der),
        p12_b64=chunk(p12_path.read_bytes()),
        ca_uuid=uuid.uuid4(),
        id_uuid=uuid.uuid4(),
        profile_uuid=uuid.uuid4(),
    ))
    out.chmod(0o600)

    print(f"Profile          {out}")
    print("\nThe profile embeds the PKCS#12 passphrase, so it is as sensitive as the")
    print("bundle itself. Get it onto the device over something you trust, then:")
    print("\n  1. open it in Safari and install it (Settings will prompt)")
    print("  2. Settings → General → About → Certificate Trust Settings")
    print("     → enable full trust for 'Archie Root CA'")
    print("\nStep 2 is not optional: iOS does not fully trust a root from a")
    print("manually-installed profile until you flip that switch.")
    return 0


def cmd_export_caddy(args: argparse.Namespace) -> int:
    """Copy what Caddy needs out of the private repo into /etc/caddy."""
    dest = Path(args.dest)
    if not dest.is_dir():
        sys.exit(f"{dest} does not exist — install Caddy first.")
    for src, mode in ((CA_CRT, 0o644), (SERVER_CRT, 0o644), (SERVER_KEY, 0o640)):
        if not src.exists():
            sys.exit(f"Missing {src} — run init-ca and server first.")
        out = dest / src.name
        out.write_bytes(src.read_bytes())
        out.chmod(mode)
        print(f"  {out}")
    print("\nNow:  sudo chown root:caddy /etc/caddy/server.key.pem")
    print("      sudo chmod 640 /etc/caddy/server.key.pem")
    print("      sudo systemctl restart caddy")
    print("\n`reload` will not work: the Caddyfile sets `admin off`, and reload")
    print("drives the admin API. Restart is the only way to apply a change.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init-ca", help="create the root CA (once)")
    p.add_argument("--force", action="store_true")
    p.set_defaults(fn=cmd_init_ca)

    p = sub.add_parser("server", help="issue the server certificate")
    p.add_argument("--ip", action="append", default=[], help="IP SAN (repeatable)")
    p.add_argument("--dns", action="append", default=[], help="DNS SAN (repeatable)")
    p.add_argument("--days", type=int, default=SERVER_DAYS)
    p.set_defaults(fn=cmd_server)

    p = sub.add_parser("device", help="issue a client certificate for one device")
    p.add_argument("name")
    p.add_argument("--days", type=int, default=DEVICE_DAYS)
    p.add_argument("--password", help="PKCS#12 passphrase (default: random, printed)")
    p.set_defaults(fn=cmd_device)

    p = sub.add_parser("ios-profile", help="build an installable .mobileconfig for an iOS device")
    p.add_argument("name")
    p.add_argument("--password", required=True, help="the PKCS#12 passphrase printed by `device`")
    p.set_defaults(fn=cmd_ios_profile)

    p = sub.add_parser("export-caddy", help="copy CA + server cert/key to /etc/caddy")
    p.add_argument("--dest", default="/etc/caddy")
    p.set_defaults(fn=cmd_export_caddy)

    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
