"""Regression cases for overlapping firmware 2.x recording blocks."""

import runpy
import unittest
from pathlib import Path

_join_recordings = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "custom_components/reolink/clip.py")
)["_join_recordings"]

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
