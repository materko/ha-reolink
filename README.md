# Reolink integration for NVR firmware 2.x

Home Assistant's official `reolink` integration, rebuilt automatically from every
Home Assistant release with a small patch that makes it work on NVRs running
**firmware 2.x** — devices for which Reolink never shipped a 3.x firmware, so
"just update the device" is not an option.

Installed through HACS, it lands in `custom_components/reolink/` and **overrides
the built-in integration**. Nothing needs to be disabled: Home Assistant always
prefers a custom integration over the one shipped with it.

**[Motion photos](docs/clips.md#motion-photos)** — Set `motion_poster: true`
on `reolink.vod_download` to select a clear frame around the trigger locally.
A matching instant JPG remains available if selection fails. Works offline
without an LLM, GPU or separate server.

Verified on an **RLN8-410-E** (hardware H3MB16, firmware `v2.0.0.269_20042901`).

## Motion event delivery

The RLN8-410-E with H3MB16 and firmware `v2.0.0.269_20042901` uses Baichuan
TCP push with ONVIF push and a five-second motion check as fallbacks.
This exact build skips ONVIF PullPoint after malformed HTTP responses.
Other models and firmware keep their normal PullPoint behavior.
See [event delivery and diagnostics](docs/events.md).

### Recorder diagnostics

On firmware 2.x NVRs, seven diagnostic entities on the recorder device
show connectivity, event transport, Baichuan activity, PullPoint policy
and activity, live buffer coverage and selected 400 errors. They refresh
from local state every ten seconds. See [values and limitations](docs/events.md#recorder-entities).

## Recent motion clips

Use each wired camera's **Clip RAM buffer** switch to choose between
fast live clips (on) and NVR-only downloads (off, the default).
Home Assistant remembers the mode per channel. Disable older automations
that periodically start buffers, as they override the switch.
Five diagnostic sensors show connection state, buffered seconds, last
save time, method and event-to-save delay. With `recent_event: true` and
`stream: sub`, downloads use the in-memory RTSP stream first. This avoids
waiting for the recorder to index an open file. A fallback applies only to
that request. The next eligible call tries RAM again. Delayed keyframes
get a second timing check against the retained buffer. See [setup, memory limits
and fallback behavior](docs/clips.md#live-substream-buffer).

A delayed RTSP fragment no longer clears the buffer just because its
arrival took more than ten seconds. The Clip connection sensor reports
[resets, delivery delays and sanitized FFmpeg errors](docs/clips.md#reader-resets-and-ffmpeg-errors).

## What is patched

For firmware 2.x NVRs, `reolink.vod_download` uses Baichuan DownloadByTime
on a dedicated connection. It requests four extra seconds at each end, reads
the first keyframe timestamp, and remuxes the requested interval without
transcoding. A per-recorder lock serializes clip downloads. The service adds
`method: baichuan` to successful direct downloads. It checks video duration
and timestamp continuity before publishing the file. The existing RTMP path
is used if the cut fails. Keep any downstream checks for short RTMP clips.

The media browser still plays recordings via RTMP. The dedicated clip
connection uses the library's BC mode for commands 143 and 144 when the
recorder advertises 01dd at login. Other connections are unchanged.

When an interval crosses two recording files, the NVR can repeat disk blocks
and cut a frame in half. Since **2026.12.3.2**, the downloader joins overlapping
blocks before decoding video and audio. It rejects unresolved jumps larger
than 250 ms before FFmpeg can rewrite the timestamps.

For fresh motion events, `recent_event: true` lets the service read an open
recording before it appears in the index. It accounts for clock drift between
Home Assistant and the NVR. Leave it off for existing NVR timestamps.

See [Downloading clips](docs/clips.md) for a service example, recording timing,
fallback behaviour and verification steps.

The build pins a commit of [materko/reolink_aio](https://github.com/materko/reolink_aio).
The library handles these firmware differences.

- **`Search` may not span two calendar months** on firmware 2.x — it answers
  `rspCode -12` ("get config failed"). Upstream deliberately queries a two-month
  range to halve the number of requests, which is exactly what breaks. Searches
  are split per month instead.
- **Browser playback uses plain RTMP.** The `/flv?...playback.bcs` wrapper
  returns 404 and the `Playback` command answers "not support"; the device's own
  web interface uses `rtmp://<host>:1935/bcs/playback.bcs?...&token=...`.
- **RTMP accepts token authentication only** — user/password fails with an I/O
  error, for live streams as well as playback.
- `GetDevInfo` reports `type` instead of `exactType` (already handled upstream).

All of it is gated behind a `firmware_v2` check, so behaviour on 3.x firmware is
untouched.

## Installation

Add this repository to HACS as a custom repository of type **Integration**, download
it, and restart Home Assistant. After setup, open **Configure** on the integration
and switch the stream protocol to **RTMP** — firmware 2.x does not serve a working
RTSP main stream.

## How it stays up to date

`.github/workflows/build.yml` runs daily. It fetches the `reolink` integration from
the newest Home Assistant release, applies `patches/fw2x.patch`, points the manifest
at the pinned library commit, and — only when the result actually differs from the
last build — commits it and publishes a release named after the Home Assistant
version. HACS then offers it as an update. A revision suffix such as `.2` identifies
a new integration build for the same upstream release.

If Home Assistant changes the same lines the patch touches, `git apply` fails and the
workflow errors out, which GitHub reports by e-mail. That is the one step no
automation can take over: someone has to decide how the two changes fit together.
When changing the component, update `patches/fw2x.patch` in the same commit.
The build recreates the component directory from upstream before applying it.

Updating the library is deliberately manual too: the `REOLINK_AIO` variable at the
top of the workflow pins an exact commit, so a build never silently picks up
something new.

## Related repositories

| Repository | Role |
| :--- | :--- |
| [materko/reolink_aio](https://github.com/materko/reolink_aio) | patched API library, branch `fw2x` |
| [materko/homeassistant-core](https://github.com/materko/homeassistant-core) | Home Assistant fork where the patch is developed, branch `fw2x` |
| [materko/reolink_cctv](https://github.com/materko/reolink_cctv) | the older standalone integration, kept as a fallback |
