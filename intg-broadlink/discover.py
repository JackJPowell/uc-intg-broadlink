"""Discover Broadlink devices in local network using the Broadlink protocol."""

import logging
from typing import Any

import broadlink_async as broadlink
from ucapi_framework import DiscoveredDevice
from ucapi_framework.discovery import BaseDiscovery

_LOG = logging.getLogger(__name__)


class BroadlinkDiscovery(BaseDiscovery):
    """Discover Broadlink devices in local network using custom protocol."""

    async def discover(self) -> list[DiscoveredDevice]:
        """
        Parse Discovery responses and return a list of DiscoveredDevice.

        :return: List of DiscoveredDevice objects discovered in the local network.
        """

        devices = await broadlink.discover(timeout=self.timeout)
        try:
            for device in devices:
                parsed_device = self._parse_device(device)
                if parsed_device:
                    self._discovered_devices.append(parsed_device)
        finally:
            for device in devices:
                await device.aclose()
        return self._discovered_devices

    def _parse_device(self, device: Any) -> DiscoveredDevice | None:
        """
        Parse a single device and return a DiscoveredDevice.

        :param device: The device to parse
        :return: DiscoveredDevice or None if parsing fails
        """
        try:
            # Use MAC address as unique identifier
            identifier = device.mac.hex() if hasattr(device, "mac") else device.host[0]
            # Fallback to device type if name is not available
            name = device.name if hasattr(device, "name") and device.name else f"Broadlink {device.type}"
            address = device.host[0] if hasattr(device, "host") else None

            if not address:
                _LOG.warning("Device missing IP address, skipping")
                return None

            return DiscoveredDevice(
                identifier=identifier,
                name=name,
                address=address,
                extra_data={},
            )
        except Exception as err:
            _LOG.error("Error parsing device: %s", err)
            return None
