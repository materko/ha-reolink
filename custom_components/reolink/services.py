"""Reolink additional services."""

import asyncio
from datetime import datetime, timedelta
from enum import StrEnum
from functools import partial
import logging
import os
from typing import TYPE_CHECKING
from urllib.parse import quote

import probatio
from reolink_aio.api import Chime
from reolink_aio.enums import ChimeToneEnum, VodRequestType
from reolink_aio.typings import VOD_file
from reolink_aio.utils import to_reolink_time_id

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN
from homeassistant.components.camera import DOMAIN as CAMERA_DOMAIN
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CommonServiceArgument
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    service,
)
from homeassistant.helpers.os_error import os_write_error
from homeassistant.helpers.template import Template
from homeassistant.util import dt as dt_util, slugify

from .clip import download, recorder_start
from .const import DOMAIN, SUPPORT_PTZ_SPEED
from .host import ReolinkHost
from .poster import save_poster
from .util import (
    get_device_uid_and_ch,
    get_seek,
    get_vod_type,
    raise_translated_error,
)

if TYPE_CHECKING:
    from .camera import ReolinkCamera


class ReolinkService(StrEnum):
    """Store keys for Reolink services."""

    PTZ_MOVE = "ptz_move"
    PLAY_CHIME = "play_chime"
    SNAPSHOT_PAST = "snapshot_past"
    VOD_LINK = "vod_link"
    VOD_DOWNLOAD = "vod_download"
    CLIP_BUFFER = "clip_buffer"


class ReolinkServiceArgument(StrEnum):
    """Store keys for Reolink service arguments."""

    SPEED = "speed"
    RINGTONE = "ringtone"
    TIMESTAMP = "timestamp"
    FILENAME = "filename"
    PRE_ROLL = "pre_roll"
    RECENT_EVENT = "recent_event"
    MOTION_POSTER = "motion_poster"
    STREAM = "stream"
    DURATION = "duration"


# How far back to look for the recording covering a moment. Continuous recording is
# stored in blocks of roughly an hour, so a few hours of margin finds the block
# without dragging in a needlessly large search.
VOD_SEARCH_MARGIN = timedelta(hours=4)

# How long past the length of a clip to wait before giving up on ffmpeg. A recorder
# usually delivers stored footage faster than real time, so this is slack, not budget.
FFMPEG_GRACE = 60

_LOGGER = logging.getLogger(__name__)


def _write_image(to_file: str, image: bytes) -> None:
    """Write the image to a file, called in the executor."""
    os.makedirs(os.path.dirname(to_file), exist_ok=True)
    with open(to_file, "wb") as img_file:
        img_file.write(image)


async def _async_snapshot_past(
    camera: ReolinkCamera, service_call: ServiceCall
) -> None:
    """Save a snapshot of a past moment in time to a file."""
    hass = camera.hass
    filename: Template = service_call.data[ReolinkServiceArgument.FILENAME]
    snapshot_file = filename.async_render()

    if not await hass.async_add_executor_job(
        hass.config.is_allowed_path, snapshot_file
    ):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="no_access_to_path",
            translation_placeholders={"filename": snapshot_file},
        )

    image = await camera.async_camera_image_past(
        service_call.data[ReolinkServiceArgument.TIMESTAMP]
    )

    try:
        await hass.async_add_executor_job(_write_image, snapshot_file, image)
    except OSError as err:
        raise os_write_error(err, snapshot_file) from err


@raise_translated_error
async def _async_play_chime(service_call: ServiceCall) -> None:
    """Play a ringtone."""
    service_data = service_call.data

    for device_id in service_data[CommonServiceArgument.DEVICE_ID]:
        device, config_entry = service.async_get_device_and_config_entry(
            service_call.hass, DOMAIN, device_id
        )
        host: ReolinkHost = config_entry.runtime_data.host
        (_device_uid, chime_id, is_chime) = get_device_uid_and_ch(
            device.identifiers, host
        )
        chime: Chime | None = host.api.chime(chime_id)
        if not is_chime or chime is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="service_not_chime",
                translation_placeholders={"device_name": str(device.name)},
            )

        ringtone = service_data[ReolinkServiceArgument.RINGTONE]
        await chime.play(ChimeToneEnum[ringtone].value)


def _clip_request(
    service_call: ServiceCall,
) -> tuple[dr.DeviceEntry, ConfigEntry, ReolinkHost, int, datetime]:
    """Resolve the camera and local start without consulting the index."""
    service_data = service_call.data
    device, config_entry = service.async_get_device_and_config_entry(
        service_call.hass, DOMAIN, service_data[CommonServiceArgument.DEVICE_ID]
    )

    host: ReolinkHost = config_entry.runtime_data.host
    (_device_uid, channel, is_chime) = get_device_uid_and_ch(
        device.identifiers, host
    )
    if is_chime or channel is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="service_not_camera",
            translation_placeholders={"device_name": str(device.name)},
        )

    timestamp = service_data.get(ReolinkServiceArgument.TIMESTAMP) or dt_util.now()
    moment = dt_util.as_local(timestamp) - timedelta(
        seconds=service_data.get(ReolinkServiceArgument.PRE_ROLL, 0)
    )

    return device, config_entry, host, channel, moment


async def _async_find_recording(
    device: dr.DeviceEntry, host: ReolinkHost, channel: int, moment: datetime, stream: str
) -> VOD_file:
    """Locate a recording for indexed playback or RTMP fallback."""
    # A search may not span two calendar months on every firmware, so never reach
    # back past the start of the month the moment falls in.
    month_start = moment.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    search_start = max(moment - VOD_SEARCH_MARGIN, month_start)

    _statuses, files = await host.api.request_vod_files(
        channel, search_start, moment + timedelta(seconds=1), stream=stream
    )

    recording = next(
        (file for file in files or [] if file.start_time <= moment <= file.end_time),
        None,
    )
    if recording is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="service_no_recording",
            translation_placeholders={
                "device_name": str(device.name),
                "moment": moment.isoformat(timespec="seconds"),
            },
        )

    return recording


@raise_translated_error
async def _async_vod_link(service_call: ServiceCall) -> ServiceResponse:
    """Return a link that plays the recording covering a given moment."""
    device, config_entry, host, channel, moment = _clip_request(service_call)
    stream = service_call.data[ReolinkServiceArgument.STREAM]
    recording = await _async_find_recording(device, host, channel, moment, stream)

    # The media source derives the seek offset from the difference between this start
    # time and the start of the block, so naming the moment here starts playback there.
    identifier = (
        f"FILE|{config_entry.entry_id}|{channel}|{stream}"
        f"|{recording.file_name}|{to_reolink_time_id(moment)}"
        f"|{recording.end_time_id}"
    )
    media_content_id = f"media-source://{DOMAIN}/{identifier}"

    return {
        "media_content_id": media_content_id,
        # Ready to hand to a navigate action or a markdown link.
        "path": f"/media-browser/browser/{quote(f'video,{media_content_id}', safe='')}",
        "start": moment.isoformat(timespec="seconds"),
        "recording_start": recording.start_time.isoformat(timespec="seconds"),
    }


@raise_translated_error
async def _async_clip_buffer(call: ServiceCall) -> None:
    """Start or stop a rolling substream for a camera on a 2.x recorder."""
    _, _, host, channel, _ = _clip_request(call)
    if not host.api.is_nvr or not host.api.firmware_v2:
        raise ServiceValidationError("Clip buffering requires a firmware 2.x NVR")
    await host.set_clip_buffer(channel, call.data["enabled"])


@raise_translated_error
async def _async_vod_download(service_call: ServiceCall) -> ServiceResponse:
    """Copy the recording covering a given moment into Home Assistant.

    Pulls the footage straight off the recorder rather than off the live stream, so
    the clip can start before the moment that triggered it without Home Assistant
    having to keep a preloaded stream running. The clip is "duration" long in total
    and "pre_roll" of that sits before the moment.
    """
    device, config_entry, host, channel, moment = _clip_request(service_call)
    service_data = service_call.data
    stream_res = service_data[ReolinkServiceArgument.STREAM]
    duration = service_data[ReolinkServiceArgument.DURATION]

    video_path = service_data.get(ReolinkServiceArgument.FILENAME) or (
        f"/media/reolink/{slugify(str(device.name))}"
        f"/{moment.strftime('%Y-%m-%d_%H-%M-%S')}.mp4"
    )

    hass = service_call.hass
    if not hass.config.is_allowed_path(video_path):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="service_path_not_allowed",
            translation_placeholders={"path": video_path},
        )

    # Imported here so that setting up the integration does not pull in ffmpeg,
    # which only this service needs.
    from homeassistant.components.ffmpeg import get_ffmpeg_manager  # noqa: PLC0415

    await hass.async_add_executor_job(
        partial(os.makedirs, os.path.dirname(video_path), exist_ok=True)
    )

    direct = host.api.is_nvr and host.api.firmware_v2
    recent = direct and service_data[ReolinkServiceArgument.RECENT_EVENT]
    event_time = moment.timestamp() + service_data[ReolinkServiceArgument.PRE_ROLL]

    reason = None
    async def saved(method):
        if direct:
            now = dt_util.utcnow()
            host.clip_results[channel] = {
                "clip_saved": now,
                "clip_method": method,
                "clip_delay": round(now.timestamp() - event_time, 2) if recent else None,
            }
            host.notify_clip(channel)
            if recent:
                hass.bus.async_fire("reolink_clip_saved", {
                    "device_id": device.id,
                    "filename": os.path.basename(video_path),
                    "saved": int(now.timestamp()),
                    "delay": host.clip_results[channel]["clip_delay"],
                    "method": method,
                    "fallback": reason,
                })

        if not service_data[ReolinkServiceArgument.MOTION_POSTER]:
            return {}

        try:
            poster_path = os.path.splitext(video_path)[0] + ".jpg"
            if not hass.config.is_allowed_path(poster_path):
                return {"poster_status": "disallowed"}
            offset = await hass.async_add_executor_job(
                save_poster, video_path, service_data[ReolinkServiceArgument.PRE_ROLL]
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Motion poster failed on channel %s (%s)", channel, type(err).__name__)
            return {"poster_status": "error"}
        if offset is None:
            return {"poster_status": "unchanged"}
        return {"poster_status": "selected", "poster_offset": offset}

    event_start = moment  # Keep HA time even after a recorder clock correction.
    attempted_tail = None

    async def try_ram(*, retry=False):
        nonlocal reason, attempted_tail
        if not recent or stream_res != "sub" or channel not in host.clip_buffers:
            return None
        buffer, _ = host.clip_buffers[channel]
        tail = buffer.parts[-1][1] if buffer.parts else None
        if retry and (tail == attempted_tail or not buffer.covers(event_start, duration)):
            return None
        attempted_tail = tail
        try:
            await buffer.save(event_start, duration, video_path)
        except Exception as err:  # noqa: BLE001
            reason = str(err) if type(err) is ValueError and str(err) in {
                "Missing pre-roll", "Missing tail", "Live stream clock discontinuity",
                "Discontinuous video", "Incomplete clip", "Invalid MP4 duration",
                "NVR time outside pre-roll", "Missing MP4 keyframe",
            } else type(err).__name__
            buffer.rejected(event_time, reason)
            reason = buffer.last_reason
            host.notify_clip(channel)
            _LOGGER.debug("Live clip unavailable on %s (%s)", channel, reason)
        else:
            buffer.accepted()
            reason = None
            return {
                **await saved("rtsp_buffer"),
                "filename": video_path,
                "start": event_start.isoformat(timespec="seconds"),
                "duration": duration,
                "recording_start": None,
                "method": "rtsp_buffer",
            }
        return None

    if result := await try_ram():
        return result
    recording = None
    if not recent:
        recording = await _async_find_recording(device, host, channel, moment, stream_res)

    if direct:
        downloaded = False
        async with host.clip_lock:
            if recent:
                # The recorder indexes an open file late. Map the event's age
                # onto its current clock without changing the recorder or HA.
                device_now = await host.api.async_get_time()
                moment = recorder_start(moment, dt_util.now(), device_now)
            try:
                await download(
                    host.api,
                    config_entry.data[CONF_PASSWORD],
                    channel,
                    moment,
                    duration,
                    stream_res,
                    get_ffmpeg_manager(hass).binary,
                    video_path,
                )
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning(
                    "Baichuan clip failed on channel %s (%s), checking RAM and indexed playback",
                    channel, type(err).__name__,
                )
            else:
                downloaded = True
        if downloaded:
            return {
                **await saved("baichuan"),
                "filename": video_path,
                "start": moment.isoformat(timespec="seconds"),
                "duration": duration,
                "recording_start": (
                    recording.start_time.isoformat(timespec="seconds")
                    if recording is not None else None
                ),
                "method": "baichuan",
            }
        # A late GOP may have completed during the network attempt.
        if result := await try_ram(retry=True):
            return result
    if recording is None:
        recording = await _async_find_recording(device, host, channel, moment, stream_res)
    filename = recording.file_name
    vod_type = get_vod_type(host, filename)
    seek = get_seek(filename, to_reolink_time_id(moment))
    if vod_type is VodRequestType.NVR_DOWNLOAD:
        # This request type addresses a recording by the span it covers, not by name.
        filename = f"{recording.start_time_id}_{recording.end_time_id}"

    _mime_type, url = await host.api.get_vod_source(
        channel, filename, stream_res, vod_type, seek
    )

    # Cut on the timestamps in the video rather than on elapsed time: a recorder
    # hands its stored footage over faster than real time, so a wall-clock cut
    # yields a clip of an unpredictable length. Only the audio is re-encoded,
    # because a recorder's audio codec is often one an MP4 cannot carry.
    process = await asyncio.create_subprocess_exec(
        get_ffmpeg_manager(hass).binary,
        *("-nostdin", "-y", "-loglevel", "error"),
        *("-i", url),
        *("-t", str(duration)),
        *("-c:v", "copy", "-c:a", "aac"),
        *("-movflags", "+faststart"),
        video_path,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        async with asyncio.timeout(duration + FFMPEG_GRACE):
            _stdout, stderr = await process.communicate()
    except TimeoutError:
        process.kill()
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="service_recording_timeout",
            translation_placeholders={"path": video_path},
        ) from None

    if process.returncode != 0:
        _LOGGER.error(
            "Saving a recording of %s failed: %s",
            host.api.camera_name(channel),
            host.api.hide_password(stderr.decode(errors="replace").strip()),
        )
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="service_recording_failed",
            translation_placeholders={"device_name": str(device.name)},
        )

    return {
        **await saved("rtmp"),
        **({"method": "rtmp"} if direct else {}),
        "filename": video_path,
        "start": moment.isoformat(timespec="seconds"),
        "duration": duration,
        "recording_start": recording.start_time.isoformat(timespec="seconds"),
    }


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Set up Reolink services."""

    hass.services.async_register(
        DOMAIN,
        ReolinkService.PLAY_CHIME,
        _async_play_chime,
        schema=probatio.Schema(
            {
                probatio.Required(CommonServiceArgument.DEVICE_ID): list[str],
                probatio.Required(ReolinkServiceArgument.RINGTONE): probatio.In(
                    [method.name for method in ChimeToneEnum][1:]
                ),
            }
        ),
    )
    hass.services.async_register(
        DOMAIN,
        ReolinkService.VOD_LINK,
        _async_vod_link,
        schema=probatio.Schema(
            {
                probatio.Required(CommonServiceArgument.DEVICE_ID): cv.string,
                probatio.Optional(ReolinkServiceArgument.TIMESTAMP): cv.datetime,
                probatio.Optional(ReolinkServiceArgument.PRE_ROLL, default=0): cv.positive_int,
                probatio.Optional(ReolinkServiceArgument.STREAM, default="sub"): probatio.In(
                    ["sub", "main"]
                ),
            }
        ),
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        ReolinkService.CLIP_BUFFER,
        _async_clip_buffer,
        schema=probatio.Schema(
            {
                probatio.Required(CommonServiceArgument.DEVICE_ID): cv.string,
                probatio.Required("enabled"): cv.boolean,
            }
        ),
    )
    hass.services.async_register(
        DOMAIN,
        ReolinkService.VOD_DOWNLOAD,
        _async_vod_download,
        schema=probatio.Schema(
            {
                probatio.Required(CommonServiceArgument.DEVICE_ID): cv.string,
                probatio.Optional(ReolinkServiceArgument.TIMESTAMP): cv.datetime,
                probatio.Optional(ReolinkServiceArgument.PRE_ROLL, default=0): cv.positive_int,
                probatio.Optional(ReolinkServiceArgument.DURATION, default=30): probatio.All(
                    cv.positive_int, probatio.Range(min=1, max=600)
                ),
                probatio.Optional(ReolinkServiceArgument.MOTION_POSTER, default=False): cv.boolean,
                probatio.Optional(ReolinkServiceArgument.RECENT_EVENT, default=False): cv.boolean,
                probatio.Optional(ReolinkServiceArgument.FILENAME): cv.string,
                probatio.Optional(ReolinkServiceArgument.STREAM, default="sub"): probatio.In(
                    ["sub", "main"]
                ),
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        ReolinkService.PTZ_MOVE,
        entity_domain=BUTTON_DOMAIN,
        schema={probatio.Required(ReolinkServiceArgument.SPEED): cv.positive_int},
        func="async_ptz_move",
        required_features=[SUPPORT_PTZ_SPEED],
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        ReolinkService.SNAPSHOT_PAST,
        entity_domain=CAMERA_DOMAIN,
        schema={
            probatio.Required(ReolinkServiceArgument.FILENAME): cv.template,
            probatio.Required(ReolinkServiceArgument.TIMESTAMP): cv.datetime,
        },
        func=_async_snapshot_past,
    )
