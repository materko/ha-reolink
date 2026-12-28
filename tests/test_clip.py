"""Regression cases for overlapping firmware 2.x recording blocks."""

import runpy
import unittest
from datetime import UTC, datetime
from pathlib import Path

module = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "custom_components/reolink/clip.py")
)
_join_recordings = module["_join_recordings"]
recorder_start = module["recorder_start"]

SIZE = 512 * 1024
HEADER = bytes(32)


async def join(data):
    async def packets():
        for offset in range(0, len(data), 8191):
            yield data[offset : offset + 8191]

    return b"".join([part async for part in _join_recordings(packets())])


class RecordingTest(unittest.IsolatedAsyncioTestCase):
    async def test_disk_overlap(self):
        blocks = [bytes([v, 1, 2, 3]) * (SIZE // 4) for v in range(10, 25)]
        for count in (2, 4):
            previous = b"".join(blocks[:11])[:-1024] + bytes(1024)
            following = b"".join(blocks[11 - count :])
            self.assertEqual(
                await join(HEADER + previous + following), HEADER + b"".join(blocks)
            )

    async def test_padding_and_partial_block(self):
        original = HEADER + bytes(SIZE * 2) + b"tail"
        self.assertEqual(await join(original), original)


class EventClockTest(unittest.TestCase):
    def test_slow_recorder_across_midnight(self):
        start = datetime.fromisoformat("2026-03-04T00:02:52+01:00")
        now = datetime.fromisoformat("2026-03-04T00:03:42+01:00")
        device = datetime.fromisoformat("2026-03-03T23:54:32+01:00")
        self.assertEqual(
            recorder_start(start, now, device).isoformat(), "2026-03-03T23:53:42+01:00"
        )

    def test_same_event_later_retry(self):
        start = datetime.fromisoformat("2026-01-15T10:29:52+01:00")
        for minute in ("30", "31"):
            now = datetime.fromisoformat(f"2026-01-15T10:{minute}:42+01:00")
            self.assertEqual(recorder_start(start, now, now), start)


class LiveBufferTest(unittest.IsolatedAsyncioTestCase):
    async def test_warmup_and_missing_tail(self):
        buffer = module["RecentStream"]()
        start = datetime.fromtimestamp(100, UTC)
        for parts in ([], [(101, 140, b"")], [(98, 137, b"")]):
            buffer.parts.clear()
            buffer.parts.extend(parts)
            with self.assertRaises(ValueError):
                await buffer.save(start, 38, "unused.mp4")

    async def test_recent_window(self):
        from unittest.mock import Mock

        buffer = module["RecentStream"]()
        buffer._write = Mock()
        buffer.parts.extend((t, t + 4, b"") for t in range(90, 160, 4))
        await buffer.save(datetime.fromtimestamp(100, UTC), 38, "unused.mp4")
        selected = buffer._write.call_args.args[1]
        self.assertEqual(selected[0][0], 98)
        self.assertEqual(selected[-1][1], 142)

    def test_fragment_health(self):
        buffer = module["RecentStream"]()
        self.assertEqual(buffer.health(100), ("starting", 0))
        buffer.parts.extend([(91, 95, b"a"), (95, 99.8, b"b")])
        self.assertEqual(buffer.health(102), ("connected", 8))
        self.assertEqual(buffer.health(112), ("stalled", 0))
        self.assertEqual(buffer.health(90), ("stalled", 0))
        buffer.parts.clear()
        buffer.reconnecting = True
        self.assertEqual(buffer.health(113), ("reconnecting", 0))

    def test_independent_channels(self):
        left, right = module["RecentStream"](), module["RecentStream"]()
        left.parts.append((50, 54, b"a"))
        self.assertEqual(left.health(55), ("connected", 4))
        self.assertEqual(right.health(55), ("starting", 0))


class TimingTest(unittest.TestCase):
    def test_isolated_late_fragment(self):
        parts = [(t, t + 4, b"") for t in [101.3, 104, 108, 112, 116]]
        self.assertEqual(module["live_epoch"](parts, [1, 5, 9, 13, 17], 20.9), 100)

    def test_clock_step(self):
        parts = [(t, t + 4, b"") for t in [100, 104, 108, 116, 120, 124]]
        with self.assertRaises(ValueError):
            module["live_epoch"](parts, [1, 5, 9, 13, 17, 21], 24.9)

class BufferedClockTest(unittest.TestCase):
    def epoch(self, delays):
        keys = [8 * i for i in range(len(delays) - 1)]
        ts = [100 + 8 * i + delay for i, delay in enumerate(delays)]
        parts = list(zip(ts, ts[1:], [b""] * len(keys)))
        return module["buffered_epoch"](parts, keys, keys[-1] + 7.8)

    def test_two_delayed_night_fragments(self):
        self.assertEqual(self.epoch([0, 0, 1.4, 0, 1.6, 0, 0]), 100)

    def test_persistent_jump_and_early_data(self):
        for delays in ([0, 0, 0, 0, 1.6, 1.6], [0, 0, -2, 0, 0, 0],
                       [0, 0, 4, 0, 0, 0], [0, 1, 0, 0]):
            with self.assertRaises(ValueError):
                self.epoch(delays)

    def test_retry_history(self):
        reader = module["RecentStream"]()
        reader.rejected(100, "Live stream clock discontinuity")
        reader.rejected(100, "Missing pre-roll")
        self.assertEqual(reader.last_reason, "Live stream clock discontinuity")
        self.assertEqual(reader.last_attempt, "Missing pre-roll")
        reader.accepted()
        reader.accepted()
        self.assertEqual(reader.ram_returns, 1)
        self.assertFalse(reader.awaiting_ram)

class StreamHealthTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.reader = module["RecentStream"]()

    def test_long_and_bunched_deliveries_keep_pre_roll(self):
        reader = self.reader
        for a,b in [(100,104),(104,116),(116,116),(116,117)]:
            reader._append(a,b,b"piece")
        self.assertEqual(reader.health(117), ("connected",17))
        self.assertEqual(reader.late_fragments, 1)
        self.assertEqual(reader.reset_count, 0)
        self.assertEqual(reader.longest_interval, 12)

    def test_clock_reversal_and_retention(self):
        for i in range(110):
            self.reader._append(i,i+1,b"piece")
        self.assertEqual(self.reader.health(110), ("connected",85))
        self.assertEqual(self.reader.reset_count, 0)
        self.reader._append(110,109,b"piece")
        self.assertEqual(self.reader.reset_count, 1)
        self.assertFalse(self.reader.parts)

    async def test_safe_stderr(self):
        from asyncio import StreamReader

        stream = StreamReader()
        stream.feed_data(b"rtsp://name:private@host/ 401 Unauthorized\n" + b"x"*90000+b"\nabc")
        stream.feed_data(b" connection reset by peer")
        stream.feed_eof()
        await self.reader._stderr(stream)
        self.assertEqual(self.reader.ffmpeg_errors, 3)
        self.assertEqual(self.reader.last_ffmpeg_error, "connection_reset")
        self.assertNotIn("private",repr(vars(self.reader)))

    async def test_reconnect_and_cancel(self):
        import asyncio
        from unittest.mock import patch, AsyncMock

        self.reader._append(10,14,b"frag")
        self.reader.header = b"old"
        self.reader._read = AsyncMock(side_effect=TimeoutError)
        with patch("asyncio.sleep",side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await self.reader.run("binary","url")
        self.assertEqual(self.reader.reset_count,1)
        self.assertEqual(self.reader.last_reset_reason,"timeout")
        self.assertEqual(self.reader.ffmpeg_errors,1)
        self.assertFalse(self.reader.header)
        self.reader._read = AsyncMock(side_effect=asyncio.CancelledError)
        with self.assertRaises(asyncio.CancelledError):
            await self.reader.run("binary","url")
        self.assertEqual(self.reader.ffmpeg_errors,1)

    def test_recover_bracketed_long_delivery(self):
        self.assertEqual(BufferedClockTest().epoch([0,0,0,4,0,0,0,0,0,0]),100)
        with self.assertRaises(ValueError):
            BufferedClockTest().epoch([0,0,0,4,4,0,0,0,0,0])
