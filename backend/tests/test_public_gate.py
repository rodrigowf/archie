"""Tests for the public (non-tailnet) door — api/public_gate.py and api/routes/public.py.

The invariants here are the ones that keep an internet-facing Archie safe, so
they are tested from the outside (through the real middleware stack) rather than
by calling helpers:

* a request that did not come through Caddy is not inspected at all;
* a request that did needs a provisioned device, on HTTP *and* on WebSocket;
* the marker header is worthless unless the public door is actually open;
* enrolment codes are single-use, expiring and rate-limited.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from starlette.testclient import TestClient

import api.public_gate as gate
from api.public_gate import CERT_HEADER, COOKIE_NAME, PUBLIC_HEADER, sha256_hex

CERT_FP = "a" * 64
TOKEN = "token-for-tests"
PROBE_PATH = "/api/config"


def _iso(dt_: datetime) -> str:
    return dt_.isoformat(timespec="seconds")


@pytest.fixture
def registry_file(tmp_path, monkeypatch):
    """Point the gate's registry at a scratch file, one per test."""
    path = tmp_path / "devices.json"
    path.write_text(json.dumps({
        "devices": [
            {"name": "ipad", "cert_fingerprint": CERT_FP, "token_sha256": None, "revoked": None},
            {"name": "a300m", "cert_fingerprint": None,
             "token_sha256": sha256_hex(TOKEN), "revoked": None},
            {"name": "gone", "cert_fingerprint": "b" * 64, "token_sha256": None,
             "revoked": "2026-01-01T00:00:00+00:00"},
        ],
        "enrollment_codes": [],
    }))
    monkeypatch.setattr(gate, "registry", gate.DeviceRegistry(path))
    monkeypatch.setattr("api.routes.public.registry", gate.registry)
    return path


@pytest.fixture
def client(registry_file, monkeypatch):
    monkeypatch.setenv(gate.ENABLE_VAR, "1")
    import api.app as app_module
    return TestClient(app_module.create_app())


def _write(path, data):
    path.write_text(json.dumps(data))


def _read(path):
    return json.loads(path.read_text())


# --------------------------------------------------------------- the private path


def test_private_requests_are_not_inspected(client):
    """No marker header means tailnet or loopback: no credential, no change."""
    assert client.get(PROBE_PATH).status_code == 200


def test_private_request_ignores_a_bogus_credential(client):
    """A stray cookie must not turn a working private request into a refusal."""
    resp = client.get(PROBE_PATH, cookies={COOKIE_NAME: "nonsense"})
    assert resp.status_code == 200


# ---------------------------------------------------------------- the public path


def test_public_request_without_a_device_is_refused(client):
    resp = client.get(PROBE_PATH, headers={PUBLIC_HEADER: "1"})
    assert resp.status_code == 401
    assert "not authorised" in resp.json()["detail"]


def test_public_request_with_a_client_certificate_is_allowed(client):
    resp = client.get(PROBE_PATH, headers={PUBLIC_HEADER: "1", CERT_HEADER: CERT_FP})
    assert resp.status_code == 200


def test_certificate_fingerprint_is_matched_case_insensitively(client):
    resp = client.get(PROBE_PATH, headers={PUBLIC_HEADER: "1", CERT_HEADER: CERT_FP.upper()})
    assert resp.status_code == 200


def test_public_request_with_a_bearer_token_is_allowed(client):
    resp = client.get(
        PROBE_PATH, headers={PUBLIC_HEADER: "1", "authorization": f"Bearer {TOKEN}"}
    )
    assert resp.status_code == 200


def test_public_request_with_the_cookie_is_allowed(client):
    resp = client.get(PROBE_PATH, headers={PUBLIC_HEADER: "1"}, cookies={COOKIE_NAME: TOKEN})
    assert resp.status_code == 200


def test_revoked_device_is_refused(client):
    resp = client.get(PROBE_PATH, headers={PUBLIC_HEADER: "1", CERT_HEADER: "b" * 64})
    assert resp.status_code == 401


def test_revocation_takes_effect_without_a_restart(client, registry_file):
    headers = {PUBLIC_HEADER: "1", CERT_HEADER: CERT_FP}
    assert client.get(PROBE_PATH, headers=headers).status_code == 200

    data = _read(registry_file)
    for device in data["devices"]:
        if device["name"] == "ipad":
            device["revoked"] = _iso(datetime.now(timezone.utc))
    _write(registry_file, data)

    assert client.get(PROBE_PATH, headers=headers).status_code == 401


def test_unparseable_registry_does_not_fail_open(client, registry_file):
    """A corrupt registry must keep refusing, not start admitting everyone."""
    registry_file.write_text("{ this is not json")
    resp = client.get(PROBE_PATH, headers={PUBLIC_HEADER: "1", CERT_HEADER: "c" * 64})
    assert resp.status_code == 401


# ------------------------------------------------------------------ the kill switch


def test_marker_header_is_refused_when_public_access_is_off(registry_file, monkeypatch):
    """With no public listener, the marker can only be a forgery — fail closed."""
    monkeypatch.delenv(gate.ENABLE_VAR, raising=False)
    import api.app as app_module
    off = TestClient(app_module.create_app())

    assert off.get(PROBE_PATH).status_code == 200
    resp = off.get(PROBE_PATH, headers={PUBLIC_HEADER: "1", CERT_HEADER: CERT_FP})
    assert resp.status_code == 401
    assert "disabled" in resp.json()["detail"]


# -------------------------------------------------------------------- WebSockets


def test_public_websocket_without_a_device_is_closed(client):
    from starlette.testclient import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect) as excinfo:
        with client.websocket_connect("/api/chat/ws", headers={PUBLIC_HEADER: "1"}):
            pass
    assert excinfo.value.code == 1008


# --------------------------------------------------------------------- enrolment


def _add_code(path, name="newdev", code="TESTCODE1234", minutes=15, used=None):
    data = _read(path)
    data["enrollment_codes"].append({
        "name": name,
        "code_sha256": sha256_hex(code),
        "expires": _iso(datetime.now(timezone.utc) + timedelta(minutes=minutes)),
        "used": used,
    })
    _write(path, data)
    return code


def test_enrolment_mints_a_device_and_burns_the_code(client, registry_file):
    code = _add_code(registry_file)
    resp = client.post("/api/public/enroll", json={"code": code},
                       headers={PUBLIC_HEADER: "1"})
    assert resp.status_code == 200
    assert resp.json()["device"] == "newdev"
    assert COOKIE_NAME in resp.cookies

    data = _read(registry_file)
    assert data["enrollment_codes"][0]["used"]
    minted = [d for d in data["devices"] if d["name"] == "newdev"]
    assert len(minted) == 1

    # The registry stores the hash, never the token the device received.
    token = resp.cookies[COOKIE_NAME]
    assert minted[0]["token_sha256"] == sha256_hex(token)
    assert token not in json.dumps(data)


def test_the_minted_cookie_actually_opens_the_door(client, registry_file):
    code = _add_code(registry_file)
    token = client.post("/api/public/enroll", json={"code": code},
                        headers={PUBLIC_HEADER: "1"}).cookies[COOKIE_NAME]
    resp = client.get(PROBE_PATH, headers={PUBLIC_HEADER: "1"}, cookies={COOKIE_NAME: token})
    assert resp.status_code == 200


def test_a_code_cannot_be_redeemed_twice(client, registry_file):
    code = _add_code(registry_file)
    first = client.post("/api/public/enroll", json={"code": code}, headers={PUBLIC_HEADER: "1"})
    assert first.status_code == 200

    second = client.post("/api/public/enroll", json={"code": code}, headers={PUBLIC_HEADER: "1"})
    assert second.status_code == 401
    assert "already been used" in second.json()["detail"]


def test_an_expired_code_is_refused(client, registry_file):
    code = _add_code(registry_file, minutes=-1)
    resp = client.post("/api/public/enroll", json={"code": code}, headers={PUBLIC_HEADER: "1"})
    assert resp.status_code == 401
    assert "expired" in resp.json()["detail"]


def test_an_unknown_code_is_refused(client, registry_file):
    resp = client.post("/api/public/enroll", json={"code": "NOPENOPENOPE"},
                       headers={PUBLIC_HEADER: "1"})
    assert resp.status_code == 401


def test_codes_are_normalised_so_the_printed_grouping_can_be_typed(client, registry_file):
    """`new-code` prints T2ZQ-43RK-297K; the dashes and case must not matter."""
    _add_code(registry_file, code="TESTCODE1234")
    resp = client.post("/api/public/enroll", json={"code": "  test-code-1234 "},
                       headers={PUBLIC_HEADER: "1"})
    assert resp.status_code == 200


def test_normalisation_does_not_make_wrong_codes_work(client, registry_file):
    _add_code(registry_file, code="TESTCODE1234")
    resp = client.post("/api/public/enroll", json={"code": "test-code-9999"},
                       headers={PUBLIC_HEADER: "1"})
    assert resp.status_code == 401


def test_enrolment_is_rate_limited(client, registry_file, monkeypatch):
    import api.routes.public as public_routes
    monkeypatch.setattr(public_routes, "_attempts", {})

    codes = [401] * public_routes.RATE_LIMIT_ATTEMPTS
    for expected in codes:
        resp = client.post("/api/public/enroll", json={"code": "WRONGWRONG12"},
                           headers={PUBLIC_HEADER: "1"})
        assert resp.status_code == expected

    resp = client.post("/api/public/enroll", json={"code": "WRONGWRONG12"},
                       headers={PUBLIC_HEADER: "1"})
    assert resp.status_code == 429


def test_the_enrolment_page_is_reachable_without_a_device(client):
    resp = client.get("/enroll", headers={PUBLIC_HEADER: "1"})
    assert resp.status_code == 200
    assert "location.hash" in resp.text


def test_enrolling_keeps_an_existing_client_certificate(client, registry_file):
    """A device can hold both credentials.

    The iPad presents its certificate on the HTTP/2 connection REST uses, but
    WebKit opens a separate connection for the WebSocket and presents nothing
    there, so that half needs the token. Enrolling must not discard the
    certificate the device already had.
    """
    code = _add_code(registry_file, name="ipad")
    resp = client.post("/api/public/enroll", json={"code": code}, headers={PUBLIC_HEADER: "1"})
    assert resp.status_code == 200

    device = [d for d in _read(registry_file)["devices"] if d["name"] == "ipad"][0]
    assert device["cert_fingerprint"] == CERT_FP
    assert device["token_sha256"]

    # Both credentials now open the door.
    assert client.get(PROBE_PATH, headers={PUBLIC_HEADER: "1", CERT_HEADER: CERT_FP}).status_code == 200
    assert client.get(
        PROBE_PATH, headers={PUBLIC_HEADER: "1"}, cookies={COOKIE_NAME: resp.cookies[COOKIE_NAME]}
    ).status_code == 200
