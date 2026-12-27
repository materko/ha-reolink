"""Time-based NVR 2.x clips, isolated from the integration's live connection."""

import asyncio
import re
import struct
import time
from collections import deque
from contextlib import aclosing
from datetime import timedelta
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from reolink_aio.baichuan.baichuan import (
    Baichuan,
    ConnectionEnum,
    EncType,
    xml_time_range,
    xmls,
)
from reolink_aio.baichuan.media_decoder import MediaStream

# 2.x can start on P frames. Only the I-frame extension carries the epoch.
_KEY = re.compile(rb"00dcH26[45].{4}[\x04-\x40]\x00\x00\x00.{8}(.{4})", re.DOTALL)
_MARGIN = timedelta(seconds=4)


def recorder_start(start, now, device_now):
    """Translate a recent HA timestamp to the NVR wall clock at second precision."""
    elapsed = round(now.timestamp() - start.timestamp())
    return device_now - timedelta(seconds=elapsed)


class ClipConnection(Baichuan):
    """Match the login response of the pinned library on a dedicated TCP session."""

    _clip_mode = EncType.AES

    def _decrypt(self, data, len_header, cmd_id, enc_type=EncType.AES):
        result = super()._decrypt(data, len_header, cmd_id, enc_type)
        if cmd_id == 1 and len_header == 20:
            self._clip_mode = EncType.BC if data[16:18] == b"\x01\xdd" else EncType.AES
        return result

    async def send(self, cmd_id, *args, **kwargs):
        if cmd_id in (2, 143, 144) and not args:
            kwargs.update(enc_type=self._clip_mode, retry=1)
        return await super().send(cmd_id, *args, **kwargs)


async def _join_recordings(chunks):
    """Replace overlapping disk blocks at 2.x recording boundaries.

    Following a 32-byte stream header the recorder sends 512 KiB blocks.
    At a file switch it can resend several blocks, starting mid-frame. The
    earlier copy can end in padding or a truncated frame. Keep the new copy
    from the beginning of the overlap, including its audio.
    """
    block_size = 512 * 1024
    pending = bytearray()
    header = True
    recent = []
    async for part in chunks:
        pending.extend(part)
        if header:
            if len(pending) < 32:
                continue
            yield bytes(pending[:32])
            del pending[:32]
            header = False
        while len(pending) >= block_size:
            block = bytes(pending[:block_size])
            del pending[:block_size]
            # Require a long, non-constant match, independent of packet splits.
            prefix = block[:65536]
            if prefix.count(prefix[:1]) < len(prefix) // 2:
                for i, previous in enumerate(recent):
                    if previous.startswith(prefix):
                        del recent[i:]
                        break
            recent.append(block)
            if len(recent) > 8:
                yield recent.pop(0)
    for block in recent:
        yield block
    if pending:
        yield bytes(pending)


class ClipStream(MediaStream):
    """Reject unresolved time jumps before FFmpeg rewrites the timestamps."""

    def decode_chunk(self, chunk: bytes, final: bool = True) -> None:
        super().decode_chunk(chunk, final)
        for previous, current in zip(self.frame_us, self.frame_us[1:], strict=False):
            # The recorder's microsecond counter wraps at 32 bits.
            if (current - previous) & 0xFFFFFFFF > 250_000:
                raise ValueError("Discontinuous source video")


async def _receive(chunks, binary, raw):
    """Stream to disk, retaining only enough bytes for a split frame header."""
    epoch = None

    async def observe():
        nonlocal epoch
        tail = b""
        async for part in _join_recordings(chunks):
            if epoch is None:
                block = tail + part
                if match := _KEY.search(block):
                    epoch = struct.unpack("<I", match[1])[0]
                tail = block[-27:]
            yield part

    stream = ClipStream()
    target = await asyncio.to_thread(raw.open, "wb")
    try:
        async with aclosing(stream.stream_mp4(observe(), binary)) as mp4:
            async for block in mp4:
                await asyncio.to_thread(target.write, block)
    finally:
        await asyncio.to_thread(target.close)
    if epoch is None:
        raise ValueError("Missing video keyframe")
    return epoch


def _cut(raw, target, start, duration, epoch, *, buffered=False):
    """Remux with an MP4 edit list for the GOP preceding the requested time."""
    import av

    offset = start.timestamp() - epoch
    if not 0 <= offset <= (85 if buffered else 10):
        raise ValueError("NVR time outside pre-roll")
    cut = raw.with_name("clip.mp4")
    with av.open(str(raw)) as src:
        video = src.streams.video[0]
        keys = [
            float(p.pts * p.time_base)
            for p in src.demux(video)
            if p.is_keyframe and p.pts is not None
        ]
    if not keys:
        raise ValueError("Missing MP4 keyframe")
    origin = keys[0] + offset
    key = max(t for t in keys if t <= origin)
    last = None
    with (
        av.open(str(raw)) as src,
        av.open(str(cut), "w", options={"movflags": "+faststart"}) as dst,
    ):
        streams = {
            s.index: dst.add_stream_from_template(s)
            for s in src.streams
            if s.type in ("audio", "video")
        }
        for p in src.demux():
            if p.pts is None or p.dts is None or p.stream.index not in streams:
                continue
            t = float(p.pts * p.time_base)
            if t >= origin + duration:
                continue
            if p.stream.type == "video":
                if t < key:
                    continue
                if last is not None and not 0 < t - last <= 0.25:
                    raise ValueError("Discontinuous video")
                last = t
            elif t < origin:
                continue
            shift = round(origin / p.time_base)
            p.pts -= shift
            p.dts -= shift
            p.stream = streams[p.stream.index]
            dst.mux(p)
    if last is None or origin + duration - last > 0.25:
        raise ValueError("Incomplete clip")
    with av.open(str(cut)) as check:
        video = check.streams.video[0]
        if abs(video.duration * video.time_base - duration) > 0.25:
            raise ValueError("Invalid MP4 duration")
    cut.replace(target)


async def download(api, password, channel, start, duration, stream, binary, filename):
    """Fetch a local-time interval and publish only after validation."""
    start = start.replace(microsecond=0)
    end = start + timedelta(seconds=duration)
    template = xmls.FileInfoListDownload.replace(
        "<logicChnBitmap>255</logicChnBitmap>", ""
    )
    body = template.format(
        channel=channel,
        uid="",
        support_sub=int(stream == "sub"),
        stream_type=stream + "Stream",
        time_range=xml_time_range(start - _MARGIN, end + _MARGIN),
    )
    bc = ClipConnection(
        api.host,
        api.username,
        password,
        api,
        port=api.baichuan.port,
        connection_type=ConnectionEnum.tcp,
    )
    target = Path(filename)
    temp = await asyncio.to_thread(TemporaryDirectory, dir=target.parent)
    try:
        raw = Path(temp.name) / "download.mp4"
        try:
            async with asyncio.timeout(duration + 45):
                await bc.login()
                chunks = bc.send_payload_stream(
                    143, body=body, stop_cmd_id=144, lock_per_device=True
                )
                async with aclosing(chunks):
                    epoch = await _receive(chunks, binary, raw)
        finally:
            await bc.logout()
        await asyncio.to_thread(_cut, raw, target, start, duration, epoch)
    finally:
        await asyncio.to_thread(temp.cleanup)


def live_epoch(parts, keys, last):
    """Align the first keyframe using multiple fragment boundaries.

    FFmpeg flushes the preceding fragment on a keyframe. Its arrival can
    be delayed by scheduling or network jitter even when PTS are intact.
    Keep the stricter endpoint check when fragment boundaries are ambiguous.
    """
    if not keys:
        raise ValueError("Missing MP4 keyframe")
    if len(keys) != len(parts) or len(keys) < 4:
        if abs(last - keys[0] - (parts[-1][1] - parts[0][0])) > 1:
            raise ValueError("Live stream clock discontinuity")
        return parts[0][0]
    anchors = [part[0] - (key - keys[0]) for part, key in zip(parts, keys, strict=True)]
    epoch = median(anchors)
    if sum(abs(t - epoch) <= 0.75 for t in anchors) * 4 < 3 * len(keys):
        raise ValueError("Live stream clock discontinuity")
    return epoch


def buffered_epoch(parts, keys, last):
    """Recover late flushes only when stable anchors bracket the disturbance."""
    if len(keys) != len(parts) or len(keys) < 5:
        raise ValueError("Live stream clock discontinuity")
    # Include the final flush, which is not the start of another stored GOP.
    anchors = [a - (key - keys[0]) for (a, _, _), key in zip(parts, keys, strict=True)]
    anchors.append(parts[-1][1] - (last - keys[0]))
    epoch = median(anchors)
    good = [abs(t - epoch) <= 0.75 for t in anchors]
    # A queue can delay arrivals but cannot make video arrive early. Require
    # recovery at the far end, never extrapolate across a persistent step.
    if (
        sum(good) * 5 < len(good) * 3
        or not good[0]
        or not good[-1]
        or any(not -0.75 <= t - epoch <= 2.5 for t in anchors)
    ):
        raise ValueError("Live stream clock discontinuity")
    return median(t for t, ok in zip(anchors, good, strict=True) if ok)


class RecentStream:
    """Bounded, in-memory RTSP substream fragments for one wired channel."""

    def __init__(self):
        self.parts = deque(maxlen=256)
        self.header = b""
        self.reconnecting = False
        self.last_reason = None
        self.last_attempt = None
        self.last_failure_start = None
        self.clock_recoveries = 0
        self.ram_returns = 0
        self.awaiting_ram = False

    def accepted(self):
        """Count the first successful RAM save after a rejected request."""
        if self.awaiting_ram:
            self.ram_returns += 1
            self.awaiting_ram = False

    def covers(self, start, duration):
        """Can a retry still recover the full interval from this reader?"""
        return bool(
            self.parts
            and self.parts[0][0] <= start.timestamp()
            and self.parts[-1][1] >= start.timestamp() + duration
        )

    def rejected(self, start, reason):
        """Keep the original reason when a later retry ages out of RAM."""
        if start != self.last_failure_start:
            self.last_failure_start = start
            self.last_reason = reason
        self.last_attempt = reason
        self.awaiting_ram = True

    def health(self, now):
        """Report completed media only, excluding stale fragments."""
        if not self.parts:
            return ("reconnecting" if self.reconnecting else "starting", 0)
        if not 0 <= now - self.parts[-1][1] <= 12:
            return ("stalled", 0)
        return ("connected", int(self.parts[-1][1] - self.parts[0][0]))

    async def run(self, binary, url):
        while True:
            try:
                await self._read(binary, url)
            except (OSError, ValueError, TimeoutError, asyncio.IncompleteReadError):
                pass
            finally:
                self.reconnecting = True
                self.parts.clear()
                self.header = b""
            await asyncio.sleep(5)

    async def _read(self, binary, url):
        proc = await asyncio.create_subprocess_exec(
            binary,
            "-nostdin",
            "-loglevel",
            "error",
            "-rtsp_transport",
            "tcp",
            "-i",
            url,
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-movflags",
            "frag_keyframe+empty_moov+default_base_moof",
            "-flush_packets",
            "1",
            "-f",
            "mp4",
            "pipe:1",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            pending = b""
            previous = None
            while True:
                async with asyncio.timeout(18):
                    box = await proc.stdout.readexactly(8)
                    size = int.from_bytes(box[:4], "big")
                    if not 8 <= size <= 4 * 1024 * 1024:
                        raise ValueError("Invalid fragment size")
                    data = box + await proc.stdout.readexactly(size - 8)
                if box[4:] in (b"ftyp", b"moov"):
                    self.header += data
                elif box[4:] == b"moof":
                    pending = data
                elif box[4:] == b"mdat" and pending:
                    now = time.time()
                    if previous is not None and not 0 < now - previous <= 10:
                        self.parts.clear()
                        previous = None
                    if previous is not None:
                        self.parts.append((previous, now, pending + data))
                    pending = b""
                    previous = now
                    while self.parts and (
                        now - self.parts[0][0] > 85
                        or sum(len(p[2]) for p in self.parts) > 8388608
                    ):
                        self.parts.popleft()
        finally:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
            await proc.communicate()

    async def save(self, start, duration, target):
        stamp = start.timestamp()
        parts = [
            p for p in self.parts if p[1] > stamp - 2 and p[0] < stamp + duration + 2
        ]
        if not parts or parts[0][0] > stamp:
            raise ValueError("Missing pre-roll")
        if parts[-1][1] < stamp + duration:
            raise ValueError("Missing tail")
        # Freeze the same generation before yielding. The reader can reconnect
        # while the worker is validating the first cut.
        header, window = self.header, list(self.parts)
        try:
            await asyncio.to_thread(
                self._write, header, parts, start, duration, Path(target)
            )
        except ValueError as err:
            if str(err) not in {
                "Live stream clock discontinuity", "NVR time outside pre-roll"
            }:
                raise
            await asyncio.to_thread(
                self._write, header, window, start, duration, Path(target), True
            )
            self.clock_recoveries += 1

    @staticmethod
    def _write(header, parts, start, duration, target, recover=False):
        with TemporaryDirectory(dir=target.parent) as tmp:
            raw = Path(tmp) / "live.mp4"
            raw.write_bytes(header + b"".join(p[2] for p in parts))
            import av

            with av.open(str(raw)) as src:
                video = src.streams.video[0]
                keys = []
                last = 0.0
                for packet in src.demux(video):
                    if packet.pts is None:
                        continue
                    last = float(packet.pts * packet.time_base)
                    if packet.is_keyframe:
                        keys.append(last)
                align = buffered_epoch if recover else live_epoch
                epoch = align(parts, keys, last)
            _cut(raw, target, start, duration, epoch, buffered=recover)
