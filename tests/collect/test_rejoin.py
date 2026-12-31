"""A session whose room subscription is gone must be repairable in place.

Regression: Douyu keeps answering heartbeats on a session that is no longer
subscribed to the room, so such a session looks healthy while receiving no
room traffic at all. Re-sending ``joingroup`` restores the stream; re-sending
``loginreq`` must never happen, because the server closes the socket.
"""

from __future__ import annotations

import ssl
from typing import Any

import pytest

from dykit.collect.collector import AsyncCollector
from dykit.collect.storage.base import StorageHandler

ROOM = 6979222


class _DummyStorage(StorageHandler):
    async def save(self, message: Any) -> None:
        _ = message

    async def close(self) -> None:
        return None


class _RejoinProbe(AsyncCollector):
    """Exposes the private re-join loop for one deterministic iteration."""

    async def run_rejoin_once(self) -> None:
        await self._rejoin_loop()

    def seed_state(self, interval: float) -> None:
        self._rejoin_interval = interval
        self._real_room_id = ROOM
        self._websocket = object()  # pyright: ignore[reportAttributeAccessIssue]

    def clear_socket(self) -> None:
        self._websocket = None


@pytest.mark.asyncio
async def test_rejoin_sends_joingroup_and_never_loginreq(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    collector = _RejoinProbe(room_id="6657", storage=_DummyStorage())
    collector.seed_state(0.01)
    sent: list[bytes] = []

    async def fake_send(payload: bytes) -> None:
        sent.append(payload)
        collector.clear_socket()  # one iteration is enough

    async def fake_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(collector, "_send_with_retry", fake_send)
    monkeypatch.setattr("dykit.collect.collector.asyncio.sleep", fake_sleep)

    await collector.run_rejoin_once()

    assert len(sent) == 1
    assert b"type@=joingroup" in sent[0]
    assert b"rid@=6979222" in sent[0]
    assert b"gid@=-9999" in sent[0]
    assert b"loginreq" not in sent[0]


@pytest.mark.asyncio
async def test_rejoin_does_nothing_without_a_socket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    collector = _RejoinProbe(room_id="6657", storage=_DummyStorage())
    collector.seed_state(0.01)
    collector.clear_socket()
    sent: list[bytes] = []

    async def fake_send(payload: bytes) -> None:
        sent.append(payload)

    monkeypatch.setattr(collector, "_send_with_retry", fake_send)

    await collector.run_rejoin_once()

    assert sent == []


@pytest.mark.asyncio
async def test_rejoin_send_failure_keeps_the_loop_alive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A broken socket must not turn into an unretrieved task exception."""
    collector = _RejoinProbe(room_id="6657", storage=_DummyStorage())
    collector.seed_state(0.01)
    attempts = 0

    async def failing_send(payload: bytes) -> None:
        nonlocal attempts
        _ = payload
        attempts += 1
        if attempts >= 2:
            collector.clear_socket()
        raise RuntimeError("socket gone")

    async def fake_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(collector, "_send_with_retry", failing_send)
    monkeypatch.setattr("dykit.collect.collector.asyncio.sleep", fake_sleep)

    await collector.run_rejoin_once()  # must not raise

    assert attempts == 2


def test_rejoin_is_disabled_by_default() -> None:
    collector = AsyncCollector("6657", _DummyStorage())
    assert collector._rejoin_interval == 0.0  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio
async def test_session_starts_and_stops_the_rejoin_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    collector = _RejoinProbe(room_id="6657", storage=_DummyStorage(), rejoin_interval=0.01)
    collector._candidate_urls = ["wss://example"]  # pyright: ignore[reportPrivateUsage]
    collector._real_room_id = ROOM  # pyright: ignore[reportPrivateUsage]
    seen: dict[str, Any] = {}

    class _FakeSocket:
        def __init__(self) -> None:
            self.sent: list[bytes] = []

        async def __aenter__(self) -> _FakeSocket:
            return self

        async def __aexit__(self, *exc: object) -> bool:
            _ = exc
            return False

        async def send(self, payload: bytes) -> None:
            self.sent.append(payload)

    socket = _FakeSocket()

    async def fake_connect(url: str, ssl_context: ssl.SSLContext) -> Any:
        _ = (url, ssl_context)
        return socket

    async def fake_process() -> None:
        seen["rejoin_task"] = collector._rejoin_task  # pyright: ignore[reportPrivateUsage]
        seen["heartbeat_task"] = collector._heartbeat_task  # pyright: ignore[reportPrivateUsage]

    monkeypatch.setattr(collector, "_connect_with_retry", fake_connect)
    monkeypatch.setattr(collector, "_process_messages", fake_process)

    await collector._try_candidates(ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))  # pyright: ignore[reportPrivateUsage]

    assert seen["rejoin_task"] is not None
    assert seen["heartbeat_task"] is not None
    assert collector._rejoin_task is None  # pyright: ignore[reportPrivateUsage]
    assert collector._heartbeat_task is None  # pyright: ignore[reportPrivateUsage]
    assert any(b"joingroup" in payload for payload in socket.sent)
