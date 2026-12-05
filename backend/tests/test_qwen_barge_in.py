"""Barge-in on the Qwen manual-VAD path (2026-12-04 regression).

Symptom reported by Rodrigo: interrupting the Qwen realtime voice model
did nothing — it kept talking, visibly heard the interruption (its input
transcript advanced while it spoke), and only reacted once it had finished
its whole reply.

Root cause: manual VAD is the default for Qwen
(``voice_vad.is_enabled_for("qwen")``), which sends
``turn_detection: None`` in ``session.update``. DashScope's own
``interrupt_response`` therefore never fires, and
``QwenVoiceProvider`` had no ``manual_vad_start_frames`` override — so a
Silero ``speech_started`` sent **nothing** upstream. The model generated
its entire reply, the relay kept relaying its audio, and the user's
committed turn parked behind the active-response gate until
``response.done`` (``defer event type=response.create`` in
``logs/voice/20261203_212449_b140c349*.log`` at t+1175.8, t+2523.7 and
t+3818.0).

The fix has four parts, all covered here:

1. ``manual_vad_start_frames`` emits ``response.cancel`` (DashScope's
   documented interrupt) when a reply exists upstream.
2. The relay suppresses audio from the reply being cancelled, so the
   chunks already in flight don't keep playing.
3. A reply that is created *after* the barge-in (it was requested before
   the user spoke, so there was nothing to cancel yet) is cancelled on
   arrival — this was 2 of the 3 occurrences in the log.
4. The relay flips the gate when it sends ``response.create`` itself, and
   the staleness watchdog is refreshed by response progress so it can no
   longer fire into the middle of a healthy long reply.
"""

from __future__ import annotations

import asyncio
import json
from collections import deque

import pytest

from orchestrator.providers.qwen_voice import QwenVoiceProvider
from orchestrator.voice_relay import VoiceRelay


def _qwen() -> QwenVoiceProvider:
    return QwenVoiceProvider(model="qwen3.5-omni-plus-realtime")


# --- provider: when is a cancel legal? ---------------------------------------


def test_no_cancel_when_nothing_is_in_flight():
    """Speech starting in a silence is an ordinary turn, not a barge-in."""
    p = _qwen()
    assert p.manual_vad_start_frames() == []


def test_cancel_once_the_reply_exists_upstream():
    p = _qwen()
    p.on_inbound_event({"type": "response.created"})
    assert p.manual_vad_start_frames() == [{"type": "response.cancel"}]


def test_no_cancel_while_the_reply_is_only_requested():
    """DashScope errors on a cancel with no response in progress.

    Between our ``response.create`` and the upstream's ``response.created``
    there is nothing to cancel; the relay re-asks on ``response.created``.
    """
    p = _qwen()
    p.mark_response_create_sent()
    assert p.response_in_flight is True
    assert p.response_created_upstream is False
    assert p.manual_vad_start_frames() == []


def test_no_cancel_after_the_reply_finished():
    p = _qwen()
    p.on_inbound_event({"type": "response.created"})
    p.on_inbound_event({"type": "response.done"})
    assert p.response_in_flight is False
    assert p.manual_vad_start_frames() == []


# --- provider: the staleness watchdog must not fire mid-reply ----------------


def test_progress_events_refresh_the_staleness_clock():
    """A healthy 28s reply used to trip the 15s watchdog and answer twice."""
    p = _qwen()
    p.on_inbound_event({"type": "response.created"})
    # Age the gate to just under stale, then stream a transcript delta.
    p._response_active_since -= p._RESPONSE_ACTIVE_STALE_SECONDS - 0.1
    p.on_inbound_event({"type": "response.audio_transcript.delta", "delta": "hi"})
    # Without the refresh this next step would cross the threshold.
    p._response_active_since -= 0.2
    assert p.gate_cleared() is False
    assert p.should_gate_event({"type": "response.create"}) is True


def test_gate_still_self_heals_when_the_reply_goes_silent():
    """The backstop survives: 15s with no progress at all still clears."""
    p = _qwen()
    p.on_inbound_event({"type": "response.created"})
    p._response_active_since -= p._RESPONSE_ACTIVE_STALE_SECONDS + 0.1
    assert p.gate_cleared() is True


def test_unacked_response_create_clears_on_the_shorter_pending_window():
    """A create the upstream dropped must not hold the next turn for 15s."""
    p = _qwen()
    p.mark_response_create_sent()
    p._response_active_since -= p._RESPONSE_PENDING_STALE_SECONDS - 0.1
    assert p.gate_cleared() is False
    p._response_active_since -= 0.2
    assert p.gate_cleared() is True


# --- relay: the barge-in sequence -------------------------------------------


class _RelayWS:
    """Minimal upstream double: records sends, replays queued frames."""

    def __init__(self, frames: list[str] | None = None):
        # The server_first handshake drains one unprompted frame via
        # ``recv()`` before the drain loop starts iterating.
        self._frames: deque[str] = deque(
            [json.dumps({"type": "session.created"}), *(frames or [])]
        )
        self.sent: list[dict] = []
        self.closed = False

    async def recv(self):
        if self._frames:
            return self._frames.popleft()
        raise asyncio.TimeoutError()

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._frames:
            return self._frames.popleft()
        await asyncio.sleep(3600)
        raise StopAsyncIteration

    async def send(self, payload: str):
        self.sent.append(json.loads(payload))

    async def close(self):
        self.closed = True

    def types(self) -> list[str]:
        return [f.get("type", "?") for f in self.sent]


async def _started_relay(
    provider: QwenVoiceProvider,
    frames: list[str] | None = None,
) -> tuple[VoiceRelay, _RelayWS, list[dict], list[str]]:
    ws = _RelayWS(frames)
    provider.open_upstream = lambda: _immediate(ws)  # type: ignore[method-assign]
    audio_out: list[dict] = []
    frontend: list[dict] = []

    async def on_audio(chunk):
        audio_out.append(chunk)

    async def on_event(ev):
        frontend.append(ev)

    relay = VoiceRelay(
        provider,
        on_audio_out=on_audio,
        on_event_for_frontend=on_event,
        session_id="t-barge-in",
    )
    await relay.start({"type": "session.update", "session": {}})
    log: list[str] = []
    relay._slog = log.append  # type: ignore[method-assign]
    return relay, ws, audio_out, log


async def _immediate(ws):
    return ws


async def _settle(n: int = 20) -> None:
    for _ in range(n):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_barge_in_cancels_the_reply_and_mutes_its_audio(monkeypatch):
    """speech_started over a live reply → response.cancel + no more audio."""
    monkeypatch.delenv("QWEN_MANUAL_VAD", raising=False)
    provider = _qwen()
    relay, ws, audio_out, log = await _started_relay(provider)
    try:
        # A reply is streaming: the upstream acked it and audio is flowing.
        provider.on_inbound_event({"type": "response.created"})
        await relay._ship_audio_out("before")

        # The user starts talking over it.
        relay._arm_barge_in()
        for frame in provider.manual_vad_start_frames():
            await relay.send_event(frame)

        assert "response.cancel" in ws.types(), ws.types()
        assert any("barge-in" in line for line in log), log

        # Audio chunks still arriving from the cancelled reply are dropped.
        await relay._ship_audio_out("tail")
        assert audio_out == ["before"], audio_out
    finally:
        await relay.stop()


@pytest.mark.asyncio
async def test_no_barge_in_when_the_model_is_not_talking(monkeypatch):
    """An ordinary turn start must not cancel or mute anything."""
    monkeypatch.delenv("QWEN_MANUAL_VAD", raising=False)
    provider = _qwen()
    relay, ws, audio_out, _ = await _started_relay(provider)
    try:
        relay._arm_barge_in()
        for frame in provider.manual_vad_start_frames():
            await relay.send_event(frame)
        assert "response.cancel" not in ws.types(), ws.types()
        assert relay._audio_out_suppressed is False
        await relay._ship_audio_out("chunk")
        assert audio_out == ["chunk"]
    finally:
        await relay.stop()


@pytest.mark.asyncio
async def test_reply_created_after_the_barge_in_is_cancelled(monkeypatch):
    """The race that caused 2 of the 3 logged occurrences.

    The user's previous turn had already asked for a reply; they resumed
    speaking before DashScope acked it, so there was nothing to cancel at
    speech_started. When ``response.created`` lands the relay must cancel
    it instead of letting it talk over them.
    """
    monkeypatch.delenv("QWEN_MANUAL_VAD", raising=False)
    provider = _qwen()
    relay, ws, audio_out, _ = await _started_relay(
        provider,
        frames=[json.dumps({"type": "response.created"})],
    )
    try:
        # Our own manual-VAD turn end asked for a reply.
        await relay.send_event({"type": "response.create"})
        assert provider.response_in_flight is True, "relay must flip the gate"
        assert provider.response_created_upstream is False

        # User resumes speaking before the ack arrives: nothing to cancel
        # yet, but the barge-in stays pending.
        relay._arm_barge_in()
        assert relay._barge_in_armed is True
        assert relay._audio_out_suppressed is True
        assert "response.cancel" not in ws.types()

        # The ack arrives → cancel it now.
        await _settle()
        assert "response.cancel" in ws.types(), ws.types()
        await relay._ship_audio_out("tail")
        assert audio_out == [], "audio from the barged-in reply must stay muted"
    finally:
        await relay.stop()


@pytest.mark.asyncio
async def test_the_next_uninterrupted_reply_is_audible_again(monkeypatch):
    """Suppression is scoped to the reply the user interrupted."""
    monkeypatch.delenv("QWEN_MANUAL_VAD", raising=False)
    provider = _qwen()
    relay, ws, audio_out, _ = await _started_relay(
        provider,
        frames=[json.dumps({"type": "response.created"})],
    )
    try:
        provider.on_inbound_event({"type": "response.created"})
        relay._arm_barge_in()
        assert relay._audio_out_suppressed is True

        # The user finishes their sentence: the reply they're about to get
        # is one they want to hear.
        relay._barge_in_armed = False
        provider.on_inbound_event({"type": "response.done"})

        # The queued response.created from the fake upstream drains.
        await _settle()
        assert relay._audio_out_suppressed is False
        await relay._ship_audio_out("new reply")
        assert audio_out == ["new reply"]
    finally:
        await relay.stop()


@pytest.mark.asyncio
async def test_terminal_event_unmutes_but_keeps_the_barge_in_armed(monkeypatch):
    """The cancelled reply is over, yet the user may still be mid-sentence.

    Unmuting on the terminal event is what keeps a lost
    ``response.created`` from muting the rest of the session; staying armed
    is what stops the *next* reply from talking over a user who hasn't
    finished.
    """
    monkeypatch.delenv("QWEN_MANUAL_VAD", raising=False)
    provider = _qwen()
    relay, ws, _, _ = await _started_relay(
        provider,
        frames=[json.dumps({"type": "response.done", "response": {}})],
    )
    try:
        provider.on_inbound_event({"type": "response.created"})
        relay._arm_barge_in()
        assert relay._audio_out_suppressed is True

        await _settle()
        assert relay._audio_out_suppressed is False, "muting must not outlive the reply"
        assert relay._barge_in_armed is True, "the user is still speaking"
    finally:
        await relay.stop()


@pytest.mark.asyncio
async def test_muting_self_heals_if_every_lifting_signal_is_lost(monkeypatch):
    """A latched mute would make the agent inaudible for the whole session."""
    monkeypatch.delenv("QWEN_MANUAL_VAD", raising=False)
    provider = _qwen()
    relay, _, audio_out, log = await _started_relay(provider)
    try:
        provider.on_inbound_event({"type": "response.created"})
        relay._arm_barge_in()
        assert await relay._ship_audio_out("muted") is False

        # No terminal event, no new response.created — everything lost.
        from orchestrator import voice_relay as vr
        relay._audio_out_suppressed_since -= vr._BARGE_IN_SUPPRESS_MAX_S + 0.1
        assert await relay._ship_audio_out("recovered") is True
        assert audio_out == ["recovered"], audio_out
        assert any("suppression stale" in line for line in log), log
    finally:
        await relay.stop()


def test_relay_and_provider_agree_on_terminal_events():
    """Two copies of the same wire fact — keep them in sync."""
    from orchestrator import voice_relay as vr

    assert vr._RESPONSE_TERMINAL_EVENT_TYPES == _qwen()._RESPONSE_TERMINAL_TYPES


@pytest.mark.asyncio
async def test_redundant_client_cancel_is_dropped(monkeypatch):
    """Clients mirror their own barge-in cancel (spec 12 V-9).

    Whichever arrives with nothing left to cancel must not be forwarded —
    DashScope answers a stray cancel with an error frame.
    """
    monkeypatch.delenv("QWEN_MANUAL_VAD", raising=False)
    provider = _qwen()
    relay, ws, _, log = await _started_relay(provider)
    try:
        await relay.send_event({"type": "response.cancel"})
        assert "response.cancel" not in ws.types(), ws.types()
        assert any("drop response.cancel" in line for line in log), log

        provider.on_inbound_event({"type": "response.created"})
        await relay.send_event({"type": "response.cancel"})
        assert "response.cancel" in ws.types(), ws.types()

        # A client's mirrored cancel for the same reply adds nothing.
        await relay.send_event({"type": "response.cancel"})
        assert ws.types().count("response.cancel") == 1, ws.types()
        assert any("already cancelled" in line for line in log), log
    finally:
        await relay.stop()


@pytest.mark.asyncio
async def test_cancel_is_legal_again_for_the_next_reply(monkeypatch):
    """The one-cancel-per-reply guard must not latch across replies."""
    monkeypatch.delenv("QWEN_MANUAL_VAD", raising=False)
    provider = _qwen()
    relay, ws, _, _ = await _started_relay(
        provider,
        frames=[json.dumps({"type": "response.created"})],
    )
    try:
        provider.on_inbound_event({"type": "response.created"})
        await relay.send_event({"type": "response.cancel"})
        provider.on_inbound_event({"type": "response.done"})

        # The queued response.created stands in for the next reply.
        await _settle()
        assert relay._cancel_sent_for_response is False
        await relay.send_event({"type": "response.cancel"})
        assert ws.types().count("response.cancel") == 2, ws.types()
    finally:
        await relay.stop()
