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
