"""Regression cases for overlapping firmware 2.x recording blocks."""

import runpy
import unittest
from datetime import datetime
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
