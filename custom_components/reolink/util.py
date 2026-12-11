"""Utility functions for the Reolink component."""

from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
import datetime as dt
import logging
from typing import TYPE_CHECKING, Any

from reolink_aio.enums import VodRequestType
from reolink_aio.exceptions import (
    ApiError,
    CredentialsInvalidError,
    InvalidContentTypeError,
    InvalidParameterError,
    LoginError,
    NoDataError,
    NotSupportedError,
    ReolinkConnectionError,
    ReolinkError,
    ReolinkTimeoutError,
    SubscriptionError,
    UnexpectedDataError,
)

from homeassistant import config_entries
from homeassistant.components.media_source import Unresolvable
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.storage import Store
from homeassistant.helpers.translation import async_get_exception_message
from homeassistant.util import dt as dt_util

from .const import DOMAIN

if TYPE_CHECKING:
    from .coordinator import ReolinkDeviceCoordinator, ReolinkFirmwareCoordinator
    from .host import ReolinkHost

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1

type ReolinkConfigEntry = config_entries.ConfigEntry[ReolinkData]


@dataclass
class ReolinkData:
    """Data for the Reolink integration."""

    host: ReolinkHost
    device_coordinator: ReolinkDeviceCoordinator
    firmware_coordinator: ReolinkFirmwareCoordinator


def is_connected(hass: HomeAssistant, config_entry: ReolinkConfigEntry) -> bool:
    """Check if an existing entry has a proper connection."""
    return (
        hasattr(config_entry, "runtime_data")
        and config_entry.state is config_entries.ConfigEntryState.LOADED
        and config_entry.runtime_data.device_coordinator.last_update_success
    )


def get_vod_type(host: ReolinkHost, filename: str) -> VodRequestType:
    """Return how a recording has to be fetched from this device."""
    if host.api.is_nvr and host.api.firmware_v2:
        # Firmware 2.x NVRs support neither the Download nor the Playback command,
        # their recordings are only reachable over plain RTMP.
        return VodRequestType.RTMP
    if host.api.is_nvr:
        return VodRequestType.NVR_DOWNLOAD
    if filename.endswith((".mp4", ".vref")):
        return VodRequestType.PLAYBACK
    return VodRequestType.RTMP


def get_seek(filename: str, start_time: str) -> int:
    """Return how far into a recording playback should start.

    A long recording is browsed as shorter segments that all carry the same file
    name, so without a seek every segment would replay the file from its start.
    "filename" is the file's playback time in UTC while start_time is in the device's
    local time, so both are converted before subtracting.
    """
    try:
        file_start = dt.datetime.strptime(filename, "%Y%m%d%H%M%S").replace(
            tzinfo=dt.UTC
        )
        segment_start = dt.datetime.strptime(start_time, "%Y%m%d%H%M%S").replace(
            tzinfo=dt_util.DEFAULT_TIME_ZONE
        )
    except ValueError:
        # Some devices name recordings instead of timestamping them; play from the start.
        _LOGGER.debug("Could not derive a seek offset from '%s'", filename)
        return 0

    return max(0, int((segment_start - file_start).total_seconds()))


def get_host(hass: HomeAssistant, config_entry_id: str) -> ReolinkHost:
    """Return the Reolink host from the config entry id."""
    config_entry: ReolinkConfigEntry | None = hass.config_entries.async_get_entry(
        config_entry_id
    )
    if (
        config_entry is None
        or config_entry.domain != DOMAIN
        or config_entry.state is not config_entries.ConfigEntryState.LOADED
    ):
        raise Unresolvable(
            translation_domain=DOMAIN,
            translation_key="config_entry_not_found",
            translation_placeholders={"config_entry_id": config_entry_id},
        )
    return config_entry.runtime_data.host


def get_store(hass: HomeAssistant, config_entry_id: str) -> Store[str]:
    """Return the reolink store."""
    return Store[str](hass, STORAGE_VERSION, f"{DOMAIN}.{config_entry_id}.json")


def get_device_uid_and_ch(
    identifiers: set[tuple[str, str]], host: ReolinkHost
) -> tuple[list[str], int | None, bool]:
    """Get the channel and the split device_uid from reolink device identifiers."""
    device_uid = []
    is_chime = False

    for dev_id in identifiers:
        if dev_id[0] == DOMAIN:
            device_uid = dev_id[1].split("_")
            if device_uid[0] == host.unique_id:
                break

    if len(device_uid) < 2:
        # NVR itself
        ch = None
    elif device_uid[1].startswith("ch") and len(device_uid[1]) <= 5:
        ch = int(device_uid[1][2:])
    elif device_uid[1].startswith("chime"):
        ch = int(device_uid[1][5:])
        is_chime = True
    elif device_uid[1].startswith("lens"):
        ch = int(device_uid[1][4:])
    else:
        device_uid_part = "_".join(device_uid[1:])
        ch = host.api.channel_for_uid(device_uid_part)
    return (device_uid, ch, is_chime)


def check_translation_key(err: ReolinkError) -> str | None:
    """Check if the translation key from the upstream library is present."""
    if not err.translation_key:
        return None
    if async_get_exception_message(DOMAIN, err.translation_key) == err.translation_key:
        # translation key not found in strings.json
        return None
    return err.translation_key


_EXCEPTION_TO_TRANSLATION_KEY = {
    ApiError: "api_error",
    InvalidContentTypeError: "invalid_content_type",
    CredentialsInvalidError: "invalid_credentials",
    LoginError: "login_error",
    NoDataError: "no_data",
    UnexpectedDataError: "unexpected_data",
    NotSupportedError: "not_supported",
    SubscriptionError: "subscription_error",
    ReolinkConnectionError: "connection_error",
    ReolinkTimeoutError: "timeout",
}


# Decorators
def raise_translated_error[**P, R](
    func: Callable[P, Awaitable[R]],
) -> Callable[P, Coroutine[Any, Any, R]]:
    """Wrap a reolink-aio function to translate any potential errors."""

    async def decorator_raise_translated_error(*args: P.args, **kwargs: P.kwargs) -> R:
        """Try a reolink-aio function and translate any potential errors."""
        try:
            return await func(*args, **kwargs)
        except InvalidParameterError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key=check_translation_key(err) or "invalid_parameter",
                translation_placeholders={"err": str(err)},
            ) from err
        except ReolinkError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key=check_translation_key(err)
                or _EXCEPTION_TO_TRANSLATION_KEY.get(type(err), "unexpected"),
                translation_placeholders={"err": str(err)},
            ) from err

    return decorator_raise_translated_error
