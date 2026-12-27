"""Motion photo tests with synthetic MP4s. Run with av and Pillow installed."""

import runpy
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import av
from PIL import Image, ImageDraw

save = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "custom_components/reolink/poster.py")
)["save_poster"]


class Posters(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def clip(self, kind):
        path = self.root / (kind + ".mp4")
        path.with_suffix(".jpg").write_bytes(b"instant")
        with av.open(str(path), "w") as out:
            stream = out.add_stream("mpeg4", rate=5)
            stream.codec_context.width, stream.codec_context.height = 192, 120
            for i in range(70):
                im = Image.new("RGB", (192, 120), "black")
                draw = ImageDraw.Draw(im)
                if kind == "ir" and i >= 40:
                    draw.rectangle((0, 0, 191, 119), fill="white")
                if kind == "flash" and i == 42:
                    draw.rectangle((15, 20, 120, 80), fill="white")
                if kind in ("red", "green") and 40 <= i <= 50:
                    draw.rectangle((i * 3 - 80, 20, i * 3 - 28, 90), fill=kind)
                for packet in stream.encode(av.VideoFrame.from_image(im)):
                    out.mux(packet)
            for packet in stream.encode():
                out.mux(packet)
        return path

    def test_keep_instant(self):
        for kind in ("still", "flash", "ir"):
            p = self.clip(kind)
            self.assertIsNone(save(p, 8))
            self.assertEqual(p.with_suffix(".jpg").read_bytes(), b"instant")

    def test_simultaneous(self):
        paths = [self.clip(k) for k in ("red", "green")]
        originals = [p.read_bytes() for p in paths]
        with ThreadPoolExecutor(2) as pool:
            offsets = list(pool.map(save, paths, [8, 8]))
        for i, p in enumerate(paths):
            self.assertTrue(8 <= offsets[i] <= 10)
            self.assertEqual(originals[i], p.read_bytes())
            with Image.open(p.with_suffix(".jpg")) as im:
                self.assertGreater(im.getpixel((78, 60))[i], 80)

    def test_failed_replace(self):
        p = self.clip("red")
        with patch("os.replace", side_effect=OSError), self.assertRaises(OSError):
            save(p, 8)
        self.assertEqual(p.with_suffix(".jpg").read_bytes(), b"instant")
        self.assertFalse(list(self.root.glob("*.tmp")))

    def test_missing_event(self):
        self.assertIsNone(save(self.clip("red"), 22))
