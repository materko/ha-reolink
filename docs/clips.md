# Downloading recorded clips

Use the camera device under the NVR in the Home Assistant action
`reolink.vod_download`. Choose an existing recording and an allowed output
directory. Use a unique filename for each event.

```yaml
action: reolink.vod_download
data:
  device_id: REPLACE_WITH_CAMERA_DEVICE_ID
  timestamp: "2026-01-15T10:30:00+01:00"
  pre_roll: 8
  duration: 38
  stream: sub
  filename: /media/reolink/front_door/2026-01-15_10-30-00.mp4
response_variable: clip
```

The example requests 10:29:52 through 10:30:30. Duration includes pre-roll.
The response gives the path in `clip.filename`. A successful direct download
also returns `clip.method` equal to `baichuan`. RTMP can produce short files,
so check the actual video duration before treating a fallback as complete.
The response's duration field is the requested duration.

## Motion photos

Add `motion_poster: true` to the action data above. The default is false.
Use a unique MP4 path per event in a separate directory for each camera.
Optionally take a `camera.snapshot` immediately using the same basename and
a lowercase `.jpg` extension. This photo is available while the video is pending.
Enabling this option authorizes replacement of that JPG. The MP4 and its
pre-roll stay intact. The setting affects future downloads only.

After a successful RAM, Baichuan or indexed RTMP save, a local worker samples
roughly every 0.4 seconds from four seconds before the trigger through five
seconds after it. The first sample is the reference. Candidates start two
seconds before the trigger, allowing for some detection delay. The score
combines sustained foreground area, movement, local detail and proximity to
the trigger. Timestamp bands are ignored in scoring. A single flash or a
uniform brightness shift should not win. This is a motion heuristic. It can
select lights or vehicles and does not identify people. Fog, a blocked lens
or a very brief event can leave too little evidence to pick a frame.

The decoder uses PyAV and Pillow on the HA host. Decoding is serialized and
runs outside the event loop. There is no model or external service. The
selected JPEG fits within 1920 × 1440. A temporary file in the same folder
is replaced atomically. The service waits for selection, while clip delay
measures time to MP4 availability. Read `poster_status` in the response:

- `selected` includes `poster_offset` in seconds from the start of the MP4.
- `unchanged` leaves the instant photo alone if no frame qualifies.
- `disallowed` or `error` indicates a path or processing problem. The video
  still succeeds. Without an initial photo there may be no JPEG.

Use a gallery that pairs matching JPG and MP4 files. Video players that
generate their own poster can still show a different frame. Refresh a cached
gallery after the download. Disable the option to keep only instant photos.

## Recording availability

The recorder needs time to write the footage. The downloader asks for an
extra four seconds on each side so it can locate a keyframe and trim the
result. In this example Baichuan requests 46 seconds from 10:29:48 to
10:30:34. The saved clip targets 38 seconds from 10:29:52 to 10:30:30.
Allow additional time for storage, transfer and concurrent requests.
By default, the service looks up the recording in the recorder's index.
An open recording may be absent from that index for several minutes.

### Recent Home Assistant events

For a firmware 2.x NVR, set `recent_event: true` in the action data and
pass the original Home Assistant event time in `timestamp`. Wait until
the post-event footage and the extra margin have been recorded. For the
38-second example, a first attempt 42 seconds after the event leaves eight
seconds of slack. Use the same timestamp on retries.

The service reads the recorder clock after acquiring the download lock,
subtracts the age of the event and the pre-roll, and requests that interval
via Baichuan before consulting the index. It does not change either clock.
The returned `start` is in recorder time. On direct success,
`recording_start` is null because the file was never looked up.
Availability varies by channel even on the same recorder. A channel can
return error 400 for a recent interval while another already serves it.
The indexed RTMP fallback can also fail while the file is open.
If no file was returned, retry after 8 seconds, then after 30 seconds,
then every two minutes with a finite retry limit. A 40–60 second delivery
time is a target. If the recorder clock was changed since
the event, the current clock offset may no longer be valid.

Leave this option off for historical timestamps read from the NVR.
The default is false and other firmware versions retain indexed playback.

## File boundaries

The media browser divides long recordings into shorter entries. To test a
real file boundary, compare recording identifiers or recording start times
on both sides. A five-minute division in the browser can still refer to the
same underlying file.

On the tested RLN8-410-E, a transfer begins with a 32-byte header. The
recorder may repeat 512 KiB blocks at file changes. The downloader buffers
up to eight recent blocks, compares their first 64 KiB, and keeps the newer
copy on a match. This preserves frames split across the join. Camera time
is read from the first I-frame. The clip is remuxed without transcoding,
so a camera that supplies HEVC requires a compatible player.

## Verification

1. Test a normal interval and one spanning a recording boundary.
2. Confirm `method`, inspect video timestamps and check the clock overlay
   across the join. A plausible MP4 duration alone can hide repeated footage.
3. Check Home Assistant logs for `Baichuan clip failed` if RTMP was used.
4. After changing the patch, run `python -m unittest discover -s tests`
   with the pinned library installed and check that the build reproduces
   the component. To roll back, install the previous release in HACS and
   restart Home Assistant.

## Live substream buffer

Open the Reolink camera device in Home Assistant and look under
Configuration for **Clip RAM buffer**. On a firmware 2.x NVR each channel
has its own switch. Off (the default) stops that channel's live reader,
discards its fragments and uses recorder downloads. Existing MP4s remain.
Keep motion triggers, recent_event and retries enabled in either mode.
The first attempt can still run after 42 seconds in NVR-only mode.
A file may take several minutes to become available.

The switch and the following action change the same persistent setting.
Home Assistant restores it on restart and integration reload. Disable any
older startup or periodic action that forces enabled to true, otherwise
that action will undo a manual choice. The setting follows the NVR channel
if you replace a camera. Removing the integration entry clears it.

```yaml
action: reolink.clip_buffer
data:
  device_id: REPLACE_WITH_CAMERA_DEVICE_ID
  enabled: true
```

This keeps one TCP RTSP connection and one FFmpeg process per camera.
Compressed fragments stay in RAM for up to 85 seconds, capped at 8 MiB
per channel plus process overhead. Set enabled to false to stop. No
recording is written until a clip is requested. Allow time to gather
pre-roll and one complete keyframe interval after connecting.

Use the download example above with recent_event set to true and stream
set to sub. With 8 seconds of pre-roll and 38 seconds total, call it
42 seconds after motion. A buffered result has method rtsp_buffer and
start in HA time. Timing is estimated from fragment arrival and includes
stream latency. Video is copied and audio encoded as AAC.

If the buffer is incomplete or disconnected the normal recorder path
remains available. On the tested RLN8-410-E, command 143 sometimes rejects
recent intervals with code 400 and can return 2560 x 1920 even when
supportSub=1 and streamType=subStream are sent. Recorder fallback can
therefore be larger or later. Main and historical requests bypass RAM.

### Reader resets and FFmpeg errors

An interval over ten seconds between two completed fragments is a delivery
warning. It no longer discards pre-roll. Back-to-back fragments may also
have identical arrival timestamps. The rolling 85-second and 8 MiB limits
still apply. MP4 validation checks video timestamps when saving. The reader
discards incompatible data on an actual restart or reversed wall clock.
It never splices two FFmpeg sessions together. The timeout for reading a
box is 18 seconds. After a read failure the reader retries after five seconds.

The Clip connection entity exposes these attributes per camera:

| Attribute | Meaning |
|---|---|
| `buffer_resets` | Number of times a nonempty buffer was discarded, excluding ordinary eviction and shutdown |
| `last_reset`, `last_reset_reason` | UTC timestamp and cause of the last discard |
| `late_fragments`, `longest_interval` | Completed intervals over 10 seconds and longest measured interval in seconds |
| `ffmpeg_errors` | Error-level stderr lines plus a read failure when no error line was reported during that process |
| `last_ffmpeg_error`, `last_ffmpeg_error_at` | Allow-listed error category and UTC time. Raw stderr and RTSP credentials are never exported |

Counters reset on reader recreation, including an HA restart, and survive
automatic FFmpeg retries. A single failure can produce multiple lines.
Compare Clip buffered seconds with the configured pre-roll and check that
the reader is connected before assuming enough history is available.
A healthy buffer now cannot restore a previous missing pre-roll.

### Camera diagnostics

| Sensor | Value |
| --- | --- |
| Clip connection | nvr_only, starting, connected, reconnecting or stalled |
| Clip buffered seconds | Duration of complete fragments available in RAM, zero for stale or stopped streams |
| Last clip saved | Time Home Assistant finished the last successful download |
| Last clip method | rtsp_buffer, baichuan or rtmp |
| Last clip delay | Seconds from the original HA event timestamp until save, including retries, for recent events |

Connection and coverage refresh every ten seconds. A gap over twelve
seconds since the last completed fragment reports stalled. The switch
indicates the requested mode even while the stream reconnects.
The last three values start unknown after an integration reload or HA
restart. Manual downloads count too. Historical requests clear the delay
because their clock can differ. These diagnostics describe the download
before any separate duration check or notification.

### Clock alignment and fallback diagnostics

RTSP fragments can arrive late even if the frames are continuous. For
clips covering at least four complete keyframe intervals, the reader
estimates the start from the median of the fragment arrival times aligned
to video timestamps. At least 75% of the estimates must agree within
750 ms. Gaps in the source video and truncated output still fail validation.
Short or ambiguous inputs retain the endpoint consistency check.

If the short window fails clock alignment or the selected start is too
far from its first keyframe, a second pass uses the same generation of
the retained RAM buffer. This is especially helpful with long keyframe
intervals at night. It requires at least five matching fragments, a stable
start and final flush, and at least 60% of the anchors within 750 ms of
the median. Early offsets over 750 ms fail. A delay over 2.5 seconds requires at
least eight fragments, a delivery interval over 10 seconds, and a return
to stable timing immediately or after one rapidly delivered fragment with
at most 2.5 seconds of residual delay. Delays over 12 seconds fail.
Frame continuity and output duration checks still run. The 10-second
alignment limit on recorder downloads stays unchanged.

Each recent substream request tries enabled RAM first, including automation
retries. Baichuan or indexed RTMP success never switches the reader off.
After a failed Baichuan attempt, the service checks for newly arrived
fragments covering the original HA interval before indexed playback.
An aged-out pre-roll cannot be reconstructed from newer RAM data.
A disconnected reader retries the substream every five seconds after
a read failure. Enabling RAM still requires time to accumulate footage.

Clip connection attributes are scoped to the current reader:

- `ram_first` indicates a running preferred RAM reader. Check the sensor
  state and buffered seconds for actual availability.
- `awaiting_ram_success` becomes true on rejection and clears on a RAM save.
- `ram_returns` counts successful returns after one or more rejected attempts.
- `clock_recoveries` counts successful wider-window timing checks.
- `last_fallback` retains the initial reason for consecutive rejections of
  the same event. `last_ram_rejection` shows the latest rejection, which
  can be missing pre-roll after a long retry. Both include manual tests.

Last clip method reports the previous save. It does not choose the next
source. A main-stream RTSP probe warning alone does not establish a
substream failure. Inspect the buffer state and rejection reason first.

Successful recent 2.x downloads fire a reolink_clip_saved event with
device_id, filename (basename), saved (Unix seconds), delay (seconds),
method and fallback. Filter by device and naming convention when building
motion-only statistics. The event fires before external verification.
