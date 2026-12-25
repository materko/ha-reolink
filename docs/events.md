# Motion event delivery

On the RLN8-410-E (H3MB16, firmware v2.0.0.269_20042901), the HTTP client
received binary data instead of a status line during ONVIF PullMessages.
The resulting BadStatusLine 400 came from the local parser. The failure
occurred while waiting for push delivery at startup. It is separate from
Baichuan clip downloads and logout.

## Behavior on this build

1. The integration subscribes to Baichuan TCP events. A connection alone
   is insufficient. The library must report active events.
2. ONVIF push remains available. The integration skips the PullPoint
   subscription, long-poll task and its startup timeout for this build.
   There is no need to change the recorder's ONVIF settings.
3. A local timer checks the push state every five seconds. When neither
   Baichuan nor a confirmed ONVIF webhook with a valid subscription is
   active, HA requests the motion and available AI states for all channels.
   This requires an active API session and respects privacy mode. Network
   polling stops when push returns. Brief motion between checks may be missed.
4. The timer is cancelled on unload. Other hardware and firmware retain
   the upstream event selection. Recheck delivery after a firmware upgrade.

## Verification

Download the integration diagnostics in Home Assistant. Look for
`event connection` (normally `TCP push`), `Baichuan events active`,
`PullPoint excluded for firmware` and `PullPoint active`. On this recorder
the last two should be true and false respectively. During startup the
connection can briefly report `Fast polling` or `ONVIF push`.

Confirm motion on the camera's binary sensor. Clip method and RTSP buffer
health describe video retrieval and are independent of motion delivery.
Run `python3.14 tests/events_ha.py` for isolated selection, recovery and
shutdown checks. The tests mock the recorder and Home Assistant scheduler.

## Recorder entities

These diagnostics belong to the recorder device. Home Assistant generates
the entity IDs using the device name. The keys below are suffixes.
Values refresh every ten seconds without additional recorder requests.

| Key | Meaning |
| --- | --- |
| nvr_online | The last coordinator update succeeded and the API session is active. Fast polling alone does not imply a disconnected NVR. |
| event_connection | tcp_push, webhook_push, onvif_push, onvif_long_polling or fast_polling. This is the selected event path, independent of video. |
| baichuan_events | The event library reports active Baichuan delivery. A TCP socket by itself is insufficient. |
| pullpoint_active | A PullPoint task is running. |
| pullpoint_excluded | The firmware exclusion applies. An inactive task on its own does not indicate exclusion. |
| connected_clip_streams | Number of fresh RTSP buffer readers. Attributes enabled and total report the configured reader count and stream channel count. |
| event_clip_errors_400 | Total 400 responses since this integration instance started. Attributes pullpoint, onvif, logout and download give the breakdown. |

The counter covers ONVIF PullMessages, other ONVIF subscription requests
(including unsubscribe and HTTP parser 400s),
Baichuan logout (command 2) and clip transfer (143 and 144). It counts
responses including retries. It does not scan historical logs or count
unrelated requests. Missing counter support is shown as unknown. Reloading
the integration or restarting Home Assistant resets the counters.

While waiting for the first alarm, a recorder can be online with video
buffering and fast_polling selected. Check the event connection after a
real motion trigger. For a dashboard, display the transport and both
PullPoint flags separately and compare fresh streams with enabled readers.
