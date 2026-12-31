"""Bounded sensor reads shared by setup detection and background polling."""

import asyncio
import logging
import math

import broadlink_async as broadlink

_LOG = logging.getLogger(__name__)
SENSOR_READ_TIMEOUT = 5
MEASUREMENT_LIMITS = {"temperature": (-100, 200), "humidity": (0, 100)}


async def read_measurements(client: broadlink.Device, log_id: str) -> dict[str, float]:
    """Return valid measurements without letting missing sensors prevent IR control."""
    check_sensors = getattr(client, "check_sensors", None)
    if not callable(check_sensors):
        return {}
    try:
        async with asyncio.timeout(SENSOR_READ_TIMEOUT):
            readings = await check_sensors()
        if not isinstance(readings, dict):
            return {}
        return {
            name: float(value)
            for name, (minimum, maximum) in MEASUREMENT_LIMITS.items()
            if isinstance(value := readings.get(name), (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            and minimum <= value <= maximum
        }
    except Exception as err:  # pylint: disable=broad-exception-caught
        _LOG.debug("[%s] Sensor read unavailable: %s", log_id, err)
        return {}
