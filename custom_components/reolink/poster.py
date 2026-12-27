"""Pick a motion poster from a completed local MP4, off the HA event loop."""

import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

_DECODE_LOCK = Lock()


def _foreground(reference, sample):
    from PIL import ImageChops, ImageStat

    shift = round(
        ImageStat.Stat(sample).median[0] - ImageStat.Stat(reference).median[0]
    )
    delta = ImageChops.subtract(sample, reference, offset=128 - shift)
    return delta.point([255 if abs(i - 128) > 18 else 0 for i in range(256)])


def _score(reference, previous, current, following):
    """Reward coherent foreground, local detail and continuing motion."""
    from PIL import ImageChops, ImageFilter, ImageStat

    # Drop isolated sensor noise and reject scene-wide exposure/IR changes.
    mask = (
        _foreground(reference, current)
        .filter(ImageFilter.BoxBlur(1))
        .point([255 if i >= 140 else 0 for i in range(256)])
    )
    area = mask.histogram()[255]
    if area < 18 or area > current.width * current.height * 0.60:
        return 0
    # A flash or a single insect streak has no nearby matching region.
    adjacent = (
        ImageChops.lighter(
            _foreground(reference, previous),
            _foreground(reference, following),
        )
        .filter(ImageFilter.BoxBlur(5))
        .point([255 if i > 8 else 0 for i in range(256)])
    )
    persistent = ImageChops.darker(mask, adjacent).histogram()[255]
    if persistent < max(10, area * 0.12):
        return 0
    moving = ImageChops.darker(mask, _foreground(previous, current)).histogram()[255]
    edges = ImageChops.difference(current, current.filter(ImageFilter.BoxBlur(1)))
    detail = min(12, ImageStat.Stat(edges, mask).mean[0])
    return (persistent**0.5 + moving**0.5) * (1 + detail / 10)


def save_poster(filename, pre_roll):
    """Replace the matching JPG atomically only on a confident selection."""
    import av

    path = Path(filename)
    if path.suffix.lower() != ".mp4":
        return None
    target = path.with_suffix(".jpg")
    # Serialize decoders even when several cameras trigger together.
    with _DECODE_LOCK, av.open(str(path)) as src:
        stream = src.streams.video[0]
        stream.codec_context.thread_count = 2
        origin = float((stream.start_time or 0) * stream.time_base)
        start = max(0, pre_roll - 4)
        if start:
            src.seek(int((origin + start) * av.time_base))
        reference = previous = candidate = best = None
        best_score = 0
        next_sample = start
        for frame in src.decode(video=0):
            if frame.time is None:
                continue
            t = frame.time - origin
            if t > pre_roll + 5.1:
                break
            if t < next_sample:
                continue
            next_sample = t + 0.36
            # Exclude timestamp and name overlays in the scoring image only.
            sample = frame.reformat(width=192, height=120).to_image().convert("L")
            sample = sample.crop((3, 10, 189, 110))
            if reference is None:
                reference = previous = sample
                continue
            if candidate is None:
                candidate, pending = sample, frame
                continue
            t = pending.time - origin
            if t >= pre_roll - 2:
                score = _score(reference, previous, candidate, sample)
                score /= 1 + abs(t - pre_roll - 1) * 0.07
                if score > best_score:
                    best_score = score
                    best = pending
            previous = candidate
            candidate, pending = sample, frame
        if best is None:
            return None
        selected = round(best.time - origin, 2)
        image = best.to_image()
        image.thumbnail((1920, 1440))
        with NamedTemporaryFile(dir=target.parent, suffix=".tmp", delete=False) as tmp:
            temp = Path(tmp.name)
        try:
            image.save(temp, "JPEG", quality=91)
            os.replace(temp, target)
        finally:
            temp.unlink(missing_ok=True)
        return selected
