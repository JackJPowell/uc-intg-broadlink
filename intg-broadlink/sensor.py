"""Sensor entities for measurements confirmed by a Broadlink device."""

from typing import Any

from ucapi import Entity, EntityTypes, sensor
from ucapi_framework import create_entity_id
from ucapi_framework.entities import SensorEntity

from config_manager import BroadlinkConfig
from rm import Broadlink


class BroadlinkSensor(SensorEntity):
    """Expose one supported temperature or humidity measurement."""

    def __init__(self, config_device: BroadlinkConfig, device: Broadlink, measurement: str):
        """Initialize a sensor with a stable ID and native measurement unit."""
        self._device = device
        self._measurement = measurement
        temperature = measurement == "temperature"
        super().__init__(
            create_entity_id(EntityTypes.SENSOR, config_device.identifier, measurement),
            f"{config_device.name} {measurement.title()}",
            features=[],
            attributes={
                sensor.Attributes.STATE: sensor.States.UNKNOWN,
                sensor.Attributes.UNIT: "°C" if temperature else "%",
            },
            device_class=sensor.DeviceClasses.TEMPERATURE if temperature else sensor.DeviceClasses.HUMIDITY,
            options={sensor.Options.NATIVE_UNIT: "°C"} if temperature else None,
        )
        self.subscribe_to_device(device)

    async def sync_state(self) -> None:
        """Mark failed or disconnected readings unavailable instead of showing stale data."""
        value = self._device.get_state().measurements.get(self._measurement)
        available = self._device.is_connected and value is not None
        attributes: dict[str, Any] = {
            sensor.Attributes.STATE: sensor.States.ON if available else sensor.States.UNAVAILABLE
        }
        if available:
            attributes[sensor.Attributes.VALUE] = value
        self.update(attributes)


def create_sensor_entities(config_device: BroadlinkConfig, device: Broadlink) -> list[Entity]:
    """Use the framework factory to advertise only confirmed measurements."""
    return [BroadlinkSensor(config_device, device, name) for name in sorted(device.supported_measurements)]
