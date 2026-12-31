"""The business-idle watchdog must not mistake protocol replies for progress."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from dykit.collect import cli as capture_cli
from dykit.collect.cli import BusinessIdleExit
from dykit.collect.collector import AsyncCollector
from dykit.collect.storage import StorageHandler


class _HangingCollector:
    """Minimal collector whose upstream connection never completes or delivers."""

    def __init__(self) -> None:
        self.message_callback: Any = None
        self.connect_task: asyncio.Task[Any] | None = None
        self.stop_called = False

    async def connect(self) -> None:
        self.connect_task = asyncio.current_task()
        await asyncio.Event().wait()

    async def stop(self) -> None:
        self.stop_called = True
        if self.connect_task is not None:
            self.connect_task.cancel()


class _NullStorage(StorageHandler):
    async def save(self, message: Any) -> None:
        _ = message

    async def close(self) -> None:
        return None


@pytest.mark.asyncio
async def test_watchdog_exits_after_the_business_idle_deadline() -> None:
    activity = asyncio.Event()
    with pytest.raises(BusinessIdleExit, match=r"No business message saved for 0\.03 seconds"):
        await asyncio.wait_for(
            capture_cli._wait_for_business_idle(activity, 0.03),  # pyright: ignore[reportPrivateUsage]
            timeout=1,
        )


@pytest.mark.asyncio
async def test_business_message_resets_the_idle_deadline() -> None:
    activity = asyncio.Event()
    seconds = 0.3
    watchdog = asyncio.create_task(
        capture_cli._wait_for_business_idle(activity, seconds)  # pyright: ignore[reportPrivateUsage]
    )
    try:
        await asyncio.sleep(0.05)
        assert not watchdog.done()
        for _ in range(4):
            activity.set()
            await asyncio.sleep(0.08)
            assert not watchdog.done(), "a saved message must postpone the deadline"
        with pytest.raises(BusinessIdleExit):
            await asyncio.wait_for(watchdog, timeout=1)
    finally:
        watchdog.cancel()


@pytest.mark.asyncio
async def test_run_collector_raises_and_cancels_capture_on_idle() -> None:
    collector: Any = _HangingCollector()
    with pytest.raises(BusinessIdleExit, match="exiting for restart"):
        await asyncio.wait_for(
            capture_cli._run_collector(  # pyright: ignore[reportPrivateUsage]
                collector, asyncio.Event(), asyncio.Event(), exit_after_idle=0.05
            ),
            timeout=1,
        )
    assert collector.stop_called
    assert collector.connect_task is not None
    assert collector.connect_task.cancelled()


@pytest.mark.asyncio
async def test_saved_business_messages_keep_run_collector_alive() -> None:
    collector: Any = _HangingCollector()
    runner = asyncio.create_task(
        capture_cli._run_collector(  # pyright: ignore[reportPrivateUsage]
            collector, asyncio.Event(), asyncio.Event(), exit_after_idle=0.3
        )
    )
    try:
        await asyncio.sleep(0)
        assert collector.message_callback is not None
        for _ in range(5):
            await asyncio.sleep(0.08)
            collector.message_callback(object())
            assert not runner.done()
        with pytest.raises(BusinessIdleExit):
            await asyncio.wait_for(runner, timeout=1)
    finally:
        runner.cancel()


@pytest.mark.asyncio
async def test_heartbeat_reply_is_not_a_business_message() -> None:
    """``mrkl`` is decoded but dropped before the callback that feeds the watchdog."""
    collector = AsyncCollector("6657", _NullStorage())
    seen: list[Any] = []
    collector.message_callback = seen.append
    await collector._handle_message(  # pyright: ignore[reportPrivateUsage]
        "mrkl", {"type": "mrkl"}
    )
    assert seen == []
    await collector._handle_message(  # pyright: ignore[reportPrivateUsage]
        "chatmsg", {"type": "chatmsg", "txt": "hello", "nn": "alice"}
    )
    assert len(seen) == 1
