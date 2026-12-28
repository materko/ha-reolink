"""Component providing support for Reolink sensors."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import override

from reolink_aio.api import Host
from reolink_aio.const import YOLO_DETECT_TYPES
from reolink_aio.enums import BatteryEnum

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from .entity import (
    RecorderDiagnosticEntity,
    ReolinkChannelCoordinatorEntity,
    ReolinkChannelEntityDescription,
    ReolinkHostCoordinatorEntity,
    ReolinkHostEntityDescription,
)
from .util import ReolinkConfigEntry, ReolinkData

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class ReolinkSensorEntityDescription(
    SensorEntityDescription,
    ReolinkChannelEntityDescription,
):
    """A class that describes sensor entities for a camera channel."""

    value: Callable[[Host, int], StateType]


@dataclass(frozen=True, kw_only=True)
class ReolinkHostSensorEntityDescription(
    SensorEntityDescription,
    ReolinkHostEntityDescription,
):
    """A class that describes host sensor entities."""

    value: Callable[[Host], StateType]


SENSORS = (
    ReolinkSensorEntityDescription(
        key="ptz_pan_position",
        cmd_id=433,
        cmd_key="GetPtzCurPos",
        translation_key="ptz_pan_position",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda api, ch: api.ptz_pan_position(ch),
        supported=lambda api, ch: api.supported(ch, "ptz_pan_position"),
    ),
    ReolinkSensorEntityDescription(
        key="ptz_tilt_position",
        cmd_id=433,
        cmd_key="GetPtzCurPos",
        translation_key="ptz_tilt_position",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda api, ch: api.ptz_tilt_position(ch),
        supported=lambda api, ch: api.supported(ch, "ptz_tilt_position"),
    ),
    ReolinkSensorEntityDescription(
        key="battery_percent",
        cmd_id=252,
        cmd_key="GetBatteryInfo",
        native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda api, ch: api.battery_percentage(ch),
        supported=lambda api, ch: api.supported(ch, "battery"),
    ),
    ReolinkSensorEntityDescription(
        key="battery_temperature",
        cmd_id=252,
        cmd_key="GetBatteryInfo",
        translation_key="battery_temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value=lambda api, ch: api.battery_temperature(ch),
        supported=lambda api, ch: api.supported(ch, "battery"),
    ),
    ReolinkSensorEntityDescription(
        key="battery_state",
        cmd_id=252,
        cmd_key="GetBatteryInfo",
        translation_key="battery_state",
        device_class=SensorDeviceClass.ENUM,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        options=[state.name for state in BatteryEnum],
        value=lambda api, ch: BatteryEnum(api.battery_status(ch)).name,
        supported=lambda api, ch: api.supported(ch, "battery"),
    ),
    ReolinkSensorEntityDescription(
        key="day_night_state",
        cmd_id=33,
        cmd_key="296",
        translation_key="day_night_state",
        device_class=SensorDeviceClass.ENUM,
        entity_category=EntityCategory.DIAGNOSTIC,
        options=["day", "night", "led_day"],
        value=lambda api, ch: api.baichuan.day_night_state(ch),
        supported=lambda api, ch: api.supported(ch, "day_night_state"),
    ),
    ReolinkSensorEntityDescription(
        key="wifi_signal",
        cmd_key="115",
        translation_key="wifi_signal",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        entity_registry_enabled_default=False,
        value=lambda api, ch: api.wifi_signal(ch),
        supported=lambda api, ch: api.supported(ch, "wifi"),
    ),
    ReolinkSensorEntityDescription(
        key="person_type",
        cmd_id=696,
        translation_key="person_type",
        device_class=SensorDeviceClass.ENUM,
        options=YOLO_DETECT_TYPES["people"],
        value=lambda api, ch: api.baichuan.ai_detect_type(ch, "person"),
        supported=lambda api, ch: (
            api.supported(ch, "ai_yolo_type") and api.supported(ch, "ai_people")
        ),
    ),
    ReolinkSensorEntityDescription(
        key="vehicle_type",
        cmd_id=696,
        translation_key="vehicle_type",
        device_class=SensorDeviceClass.ENUM,
        options=YOLO_DETECT_TYPES["vehicle"],
        value=lambda api, ch: api.baichuan.ai_detect_type(ch, "vehicle"),
        supported=lambda api, ch: (
            api.supported(ch, "ai_yolo_type") and api.supported(ch, "ai_vehicle")
        ),
    ),
    ReolinkSensorEntityDescription(
        key="animal_type",
        cmd_id=696,
        translation_key="animal_type",
        device_class=SensorDeviceClass.ENUM,
        options=YOLO_DETECT_TYPES["dog_cat"],
        value=lambda api, ch: api.baichuan.ai_detect_type(ch, "dog_cat"),
        supported=lambda api, ch: (
            api.supported(ch, "ai_yolo_type") and api.supported(ch, "ai_dog_cat")
        ),
    ),
)

HOST_SENSORS = (
    ReolinkHostSensorEntityDescription(
        key="wifi_signal",
        cmd_id=464,
        cmd_key="115",
        translation_key="wifi_signal",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        entity_registry_enabled_default=False,
        value=lambda api: api.wifi_signal(),
        supported=lambda api: api.supported(None, "wifi") and api.wifi_connection(),
    ),
    ReolinkHostSensorEntityDescription(
        key="cpu_usage",
        cmd_key="GetPerformance",
        translation_key="cpu_usage",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value=lambda api: api.cpu_usage,
        supported=lambda api: api.supported(None, "performance"),
    ),
)

HDD_SENSORS = (
    ReolinkSensorEntityDescription(
        key="storage",
        cmd_key="GetHddInfo",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value=lambda api, idx: api.hdd_storage(idx),
        supported=lambda api, idx: api.supported(None, "hdd"),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ReolinkConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up a Reolink IP Camera."""
    reolink_data: ReolinkData = config_entry.runtime_data

    entities: list[
        ReolinkSensorEntity | ReolinkHostSensorEntity | ReolinkHddSensorEntity | ClipSensor | RecorderMetric
    ] = [
        ReolinkSensorEntity(reolink_data, channel, entity_description)
        for entity_description in SENSORS
        for channel in reolink_data.host.api.stream_channels
        if entity_description.supported(reolink_data.host.api, channel)
    ]
    entities.extend(
        ReolinkHostSensorEntity(reolink_data, entity_description)
        for entity_description in HOST_SENSORS
        if entity_description.supported(reolink_data.host.api)
    )
    entities.extend(
        ReolinkHddSensorEntity(reolink_data, hdd_index, entity_description)
        for entity_description in HDD_SENSORS
        for hdd_index in reolink_data.host.api.hdd_list
        if entity_description.supported(reolink_data.host.api, hdd_index)
    )
    host = reolink_data.host
    if host.api.is_nvr and host.api.firmware_v2:
        entities.extend(
            ClipSensor(reolink_data, channel, description)
            for channel in host.api.stream_channels
            for description in CLIP_SENSORS
        )
        entities.extend(RecorderMetric(reolink_data, d) for d in RECORDER_METRICS)
    async_add_entities(entities)


class ReolinkSensorEntity(ReolinkChannelCoordinatorEntity, SensorEntity):
    """Base sensor class for Reolink IP camera sensors."""

    entity_description: ReolinkSensorEntityDescription

    def __init__(
        self,
        reolink_data: ReolinkData,
        channel: int,
        entity_description: ReolinkSensorEntityDescription,
    ) -> None:
        """Initialize Reolink sensor."""
        self.entity_description = entity_description
        super().__init__(reolink_data, channel)

    @property
    @override
    def native_value(self) -> StateType | date | datetime | Decimal:
        """Return the value reported by the sensor."""
        return self.entity_description.value(self._host.api, self._channel)


class ReolinkHostSensorEntity(ReolinkHostCoordinatorEntity, SensorEntity):
    """Base sensor class for Reolink host sensors."""

    entity_description: ReolinkHostSensorEntityDescription

    def __init__(
        self,
        reolink_data: ReolinkData,
        entity_description: ReolinkHostSensorEntityDescription,
    ) -> None:
        """Initialize Reolink host sensor."""
        self.entity_description = entity_description
        super().__init__(reolink_data)

    @property
    @override
    def native_value(self) -> StateType | date | datetime | Decimal:
        """Return the value reported by the sensor."""
        return self.entity_description.value(self._host.api)


class ReolinkHddSensorEntity(ReolinkHostCoordinatorEntity, SensorEntity):
    """Base sensor class for Reolink storage device sensors."""

    entity_description: ReolinkSensorEntityDescription

    def __init__(
        self,
        reolink_data: ReolinkData,
        hdd_index: int,
        entity_description: ReolinkSensorEntityDescription,
    ) -> None:
        """Initialize Reolink storage device sensor."""
        self.entity_description = entity_description
        super().__init__(reolink_data)
        self._hdd_index = hdd_index
        self._attr_translation_placeholders = {"hdd_index": str(hdd_index)}
        self._attr_unique_id = (
            f"{self._host.unique_id}_{hdd_index}_{entity_description.key}"
        )
        if self._host.api.hdd_type(hdd_index) == "HDD":
            self._attr_translation_key = "hdd_storage"
        else:
            self._attr_translation_key = "sd_storage"

    @property
    @override
    def native_value(self) -> StateType | date | datetime | Decimal:
        """Return the value reported by the sensor."""
        return self.entity_description.value(self._host.api, self._hdd_index)

    @property
    @override
    def available(self) -> bool:
        """Return True if entity is available."""
        return self._host.api.hdd_available(self._hdd_index) and super().available


@dataclass(frozen=True, kw_only=True)
class ClipDescription(SensorEntityDescription, ReolinkChannelEntityDescription):
    """Diagnostic data local to Home Assistant."""

    entity_category: EntityCategory = EntityCategory.DIAGNOSTIC
    always_available: bool = True


CLIP_SENSORS = (
    ClipDescription(
        key="clip_connection",
        name="Clip connection",
        translation_key="clip_connection",
        device_class=SensorDeviceClass.ENUM,
        options=["nvr_only", "starting", "connected", "reconnecting", "stalled"],
    ),
    ClipDescription(
        key="clip_seconds",
        name="Clip buffered seconds",
        translation_key="clip_seconds",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement="s",
    ),
    ClipDescription(
        key="clip_saved",
        name="Last clip saved",
        translation_key="clip_saved",
        device_class=SensorDeviceClass.TIMESTAMP,
    ),
    ClipDescription(
        key="clip_method",
        name="Last clip method",
        translation_key="clip_method",
        device_class=SensorDeviceClass.ENUM,
        options=["rtsp_buffer", "baichuan", "rtmp"],
    ),
    ClipDescription(
        key="clip_delay",
        name="Last clip delay",
        translation_key="clip_delay",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement="s",
    ),
)


class ClipSensor(ReolinkChannelCoordinatorEntity, SensorEntity):
    """Report the actual stream health and the latest successful download."""

    def __init__(self, data, channel, description):
        self.entity_description = description
        super().__init__(data, channel)

    @property
    def native_value(self):
        key = self.entity_description.key
        if key == "clip_connection":
            return self._host.clip_health(self._channel)[0]
        if key == "clip_seconds":
            return self._host.clip_health(self._channel)[1]
        return self._host.clip_results.get(self._channel, {}).get(key)

    @property
    def extra_state_attributes(self):
        if self.entity_description.key != "clip_connection":
            return None
        current = self._host.clip_buffers.get(self._channel)
        reader = current[0] if current else None
        return {
            "buffer_resets": reader.reset_count if reader else None,
            "last_reset": reader.last_reset if reader else None,
            "last_reset_reason": reader.last_reset_reason if reader else None,
            "late_fragments": reader.late_fragments if reader else None,
            "longest_interval": reader.longest_interval if reader else None,
            "ffmpeg_errors": reader.ffmpeg_errors if reader else None,
            "last_ffmpeg_error": reader.last_ffmpeg_error if reader else None,
            "last_ffmpeg_error_at": reader.last_ffmpeg_error_at if reader else None,
            "last_fallback": reader.last_reason if reader else None,
            "last_ram_rejection": reader.last_attempt if reader else None,
            "clock_recoveries": reader.clock_recoveries if reader else 0,
            "ram_returns": reader.ram_returns if reader else 0,
            "ram_first": reader is not None and not current[1].done(),
            "awaiting_ram_success": reader.awaiting_ram if reader else False,
        }

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        listeners = self._host.clip_listeners[self._channel]
        listeners.add(self.async_write_ha_state)
        self.async_on_remove(lambda: listeners.discard(self.async_write_ha_state))
        if self.entity_description.key in ("clip_connection", "clip_seconds"):
            self.async_on_remove(
                async_track_time_interval(
                    self.hass, self._refresh, timedelta(seconds=10)
                )
            )

    @callback
    def _refresh(self, now):
        self.async_write_ha_state()


@dataclass(frozen=True, kw_only=True)
class RecorderMetricDescription(SensorEntityDescription, ReolinkHostEntityDescription):
    """Local recorder telemetry."""

    entity_category: EntityCategory = EntityCategory.DIAGNOSTIC


RECORDER_METRICS = (
    RecorderMetricDescription(
        key="event_connection",
        name="Event connection",
        translation_key="event_connection",
        device_class=SensorDeviceClass.ENUM,
        options=[
            "tcp_push",
            "webhook_push",
            "onvif_push",
            "onvif_long_polling",
            "fast_polling",
        ],
    ),
    RecorderMetricDescription(
        key="connected_clip_streams",
        name="Connected clip streams",
        translation_key="connected_clip_streams",
        always_available=True,
    ),
    RecorderMetricDescription(
        key="event_clip_errors_400",
        name="Event clip errors 400",
        translation_key="event_clip_errors_400",
        always_available=True,
    ),
)


class RecorderMetric(RecorderDiagnosticEntity, SensorEntity):
    """Read transport, live buffer coverage and session error counters."""

    @property
    def native_value(self):
        key = self.entity_description.key
        if key == "event_connection":
            return self._host.event_connection.lower().replace(" ", "_")
        if key == "connected_clip_streams":
            return sum(
                self._host.clip_health(ch)[0] == "connected"
                for ch in self._host.api.stream_channels
            )
        counts = getattr(self._host.api, "event_clip_errors_400", None)
        return sum(counts.values()) if counts is not None else None

    @property
    def extra_state_attributes(self):
        key = self.entity_description.key
        if key == "connected_clip_streams":
            channels = self._host.api.stream_channels
            return {
                "total": len(channels),
                "enabled": sum(
                    self._host.clip_settings.get(str(ch), False) for ch in channels
                ),
            }
        if key == "event_clip_errors_400":
            counts = getattr(self._host.api, "event_clip_errors_400", None)
            return dict(counts) if counts is not None else None
        return None
