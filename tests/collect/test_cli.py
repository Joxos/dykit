"""Tests for the capture CLI."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest

from dykit.collect.cli import app

from ..cli_test_runner import CliRunner

PATCH_ASYNC_COLLECTOR = "dykit.collect.cli.AsyncCollector"


class _IdleCollector:
    """A collector whose upstream never delivers a business message."""

    def __init__(self) -> None:
        self.message_callback: Any = None
        self.connect_task: asyncio.Task[Any] | None = None
        self.stop_called = False
        self.rotations = 0
        self.totals = {"committed": 0, "flushes": 0, "flush_errors": 0}

    async def connect(self) -> None:
        self.connect_task = asyncio.current_task()
        await asyncio.Event().wait()

    async def stop(self) -> None:
        self.stop_called = True
        if self.connect_task is not None:
            self.connect_task.cancel()

    async def aclose(self) -> None:
        return None


def _meta_of(path: Path) -> dict[str, str]:
    conn = sqlite3.connect(str(path))
    try:
        return dict(conn.execute("SELECT key, value FROM meta").fetchall())
    finally:
        conn.close()


class TestCollectCommand:
    def test_collect_version_option(self, runner: CliRunner) -> None:
        result = runner.invoke(app, ["--version"])
        assert result.exit_code == 0
        assert "dykit" in result.output

    def test_collect_help_shows_human_labels(self, runner: CliRunner) -> None:
        result = runner.invoke(app, ["--help"])
        assert result.exit_code == 0
        assert "chatmsg（弹幕）" in result.output
        assert "dgb（礼物）" in result.output

    def test_collect_with_and_without_mutex(self, runner: CliRunner) -> None:
        result = runner.invoke(
            app,
            ["-r", "6657", "--with", "chatmsg", "--without", "uenter"],
        )
        # Usage errors exit 2; runtime failures exit 1.
        assert result.exit_code == 2
        assert "Cannot use --with and --without together" in result.output

    def test_collect_default_sqlite_run_file(
        self, runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        mock_collector = MagicMock()
        mock_collector.connect = AsyncMock(return_value=None)
        mock_collector.aclose = AsyncMock(return_value=None)

        with patch(PATCH_ASYNC_COLLECTOR, return_value=mock_collector) as mock_collector_cls:
            result = runner.invoke(app, ["-r", "6657"])

        assert result.exit_code == 0
        dbs = list(tmp_path.glob("dycap-data/*.db"))
        assert len(dbs) == 1
        mock_collector_cls.assert_called_once_with(
            "6657",
            ANY,
            ws_url=None,
            type_filter=None,
            type_exclude=None,
            message_callback=ANY,
            sink_factory=ANY,
            data_dir=ANY,
            rejoin_interval=0.0,
        )
        meta = _meta_of(dbs[0])
        assert meta["room"] == "6657"
        assert "started_at" in meta
        assert "ended_at" in meta
        assert meta["messages"] == "0"
        assert meta["flush_errors"] == "0"

    def test_collect_custom_output_path(self, runner: CliRunner, tmp_path: Path) -> None:
        mock_collector = MagicMock()
        mock_collector.connect = AsyncMock(return_value=None)
        mock_collector.aclose = AsyncMock(return_value=None)
        out = tmp_path / "runs" / "my-run.db"

        with patch(PATCH_ASYNC_COLLECTOR, return_value=mock_collector):
            result = runner.invoke(app, ["-r", "6657", "-o", str(out)])

        assert result.exit_code == 0
        assert out.exists()
        assert _meta_of(out)["room"] == "6657"

    def test_collect_refuses_existing_db(self, runner: CliRunner, tmp_path: Path) -> None:
        out = tmp_path / "exists.db"
        out.write_bytes(b"")

        result = runner.invoke(app, ["-r", "6657", "-o", str(out)])

        assert result.exit_code == 1
        assert "already exists" in result.output

    def test_collect_with_type_filter(self, runner: CliRunner, tmp_path: Path) -> None:
        mock_collector = MagicMock()
        mock_collector.connect = AsyncMock(return_value=None)
        mock_collector.aclose = AsyncMock(return_value=None)

        with patch(PATCH_ASYNC_COLLECTOR, return_value=mock_collector) as mock_collector_cls:
            result = runner.invoke(
                app,
                ["-r", "6657", "-o", str(tmp_path / "filter.db"), "--with", "chatmsg,dgb"],
            )

        assert result.exit_code == 0
        mock_collector_cls.assert_called_once_with(
            "6657",
            ANY,
            ws_url=None,
            type_filter=["chatmsg", "dgb"],
            type_exclude=None,
            message_callback=ANY,
            sink_factory=ANY,
            data_dir=ANY,
            rejoin_interval=0.0,
        )

    def test_collect_forwards_rejoin_interval(self, runner: CliRunner, tmp_path: Path) -> None:
        """The re-join cadence is an operator decision, so the CLI must pass it through."""
        mock_collector = MagicMock()
        mock_collector.connect = AsyncMock(return_value=None)
        mock_collector.aclose = AsyncMock(return_value=None)
        out = tmp_path / "rejoin.db"

        with patch(PATCH_ASYNC_COLLECTOR, return_value=mock_collector) as mock_collector_cls:
            result = runner.invoke(app, ["-r", "6657", "-o", str(out), "--rejoin-interval", "45"])

        assert result.exit_code == 0
        assert mock_collector_cls.call_args.kwargs["rejoin_interval"] == 45.0

    def test_idle_timeout_exits_nonzero_and_closes_run_file(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        out = tmp_path / "idle.db"
        fake = _IdleCollector()
        with patch(PATCH_ASYNC_COLLECTOR, return_value=fake):
            result = runner.invoke(app, ["-r", "6657", "-o", str(out), "--exit-after-idle", "0.05"])

        assert result.exit_code == 1
        assert "No business message saved for 0.05 seconds; exiting for restart" in result.output
        assert fake.stop_called
        meta = _meta_of(out)
        assert "ended_at" in meta
        assert meta["room"] == "6657"
