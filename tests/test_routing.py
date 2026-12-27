"""Exercise the actual download action with HA and the NVR stubbed out."""

import ast
import asyncio
from datetime import UTC, datetime, timedelta
from functools import partial
import logging
import os
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[1] / "custom_components/reolink"
clip = runpy.run_path(str(ROOT / "clip.py"))


class Routing(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # Isolate the service from decorators, HA imports and hardware.
        tree = ast.parse((ROOT / "services.py").read_text(encoding="utf8"))
        action = next(
            f for f in tree.body if getattr(f, "name", "") == "_async_vod_download"
        )
        action.decorator_list.clear()
        tree.body = [action]
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.start = datetime.fromtimestamp(100, UTC)
        self.reader = clip["RecentStream"]()
        self.reader.parts.append((98, 134, b""))
        self.reader._write = MagicMock()
        self.host = MagicMock(
            clip_buffers={0: (self.reader, None)}, clip_lock=asyncio.Lock()
        )
        self.host.api.async_get_time = AsyncMock(
            return_value=self.start - timedelta(minutes=9)
        )
        self.call = MagicMock()
        self.call.hass.async_add_executor_job = AsyncMock()
        self.call.data = dict(
            STREAM="sub",
            DURATION=38,
            PRE_ROLL=8,
            RECENT_EVENT=True,
            MOTION_POSTER=False,
            FILENAME=str(Path(tmp.name) / "clip.mp4"),
        )
        self.download = AsyncMock()
        env = dict(
            globals(),
            ServiceCall=object,
            ServiceResponse=dict,
            ReolinkServiceArgument=SimpleNamespace(**{k: k for k in self.call.data}),
            _clip_request=lambda _: (
                MagicMock(),
                MagicMock(),
                self.host,
                0,
                self.start,
            ),
            CONF_PASSWORD="test",
            download=self.download,
            recorder_start=clip["recorder_start"],
            dt_util=SimpleNamespace(now=lambda: self.start, utcnow=lambda: self.start),
            _LOGGER=logging.getLogger(__name__),
        )
        exec(compile(tree, "services.py", "exec"), env)
        self.run_action = env["_async_vod_download"]
        stub = patch.dict(sys.modules, {"homeassistant.components.ffmpeg": MagicMock()})
        stub.start()
        self.addCleanup(stub.stop)

    async def test_next_call_returns_to_ram(self):
        self.assertEqual((await self.run_action(self.call))["method"], "baichuan")
        self.reader.parts.append((134, 142, b""))
        self.assertEqual((await self.run_action(self.call))["method"], "rtsp_buffer")
        self.download.assert_awaited_once()
        self.assertEqual(self.reader.ram_returns, 1)

    async def test_delayed_fragment_during_failed_download(self):
        async def late(*args):
            self.reader.parts.append((134, 142, b""))
            raise TimeoutError

        self.download.side_effect = late
        with self.assertLogs(__name__, level="WARNING"):
            result = await self.run_action(self.call)
        self.assertEqual(result["method"], "rtsp_buffer")
        self.assertEqual(self.reader._write.call_args.args[2], self.start)
        self.assertEqual(self.reader.ram_returns, 1)

    async def test_disabled_stays_disabled(self):
        self.host.clip_buffers.clear()
        self.assertEqual((await self.run_action(self.call))["method"], "baichuan")
        self.reader._write.assert_not_called()
