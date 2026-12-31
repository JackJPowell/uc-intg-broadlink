#!/usr/bin/env python3
"""Broadlink communication for the Remote Two/3 integration driver."""

import asyncio
import logging
from asyncio import AbstractEventLoop
from base64 import b64decode, b64encode
from contextlib import aclosing, suppress
from dataclasses import dataclass, field
from datetime import timedelta
from typing import cast

import broadlink_async as broadlink
from broadlink_async.exceptions import BroadlinkException, ReadError, StorageError
from broadlink_async.remote import rmmini
from ucapi import StatusCodes
from ucapi.media_player import States as PowerState
from ucapi_framework import (
    BaseIntegrationDriver,
)
from ucapi_framework.device import ExternalClientDevice

from config_manager import BroadlinkConfig, BroadlinkConfigManager
from measurements import MEASUREMENT_LIMITS, read_measurements

_LOG = logging.getLogger(__name__)

LEARNING_TIMEOUT = timedelta(seconds=30)
SENSOR_POLL_INTERVAL = 300


@dataclass
class BroadlinkDeviceState:
    """Shared device state for all entities associated with a Broadlink device."""

    state: PowerState = PowerState.OFF
    media_title: str = ""
    media_artist: str = ""
    source_list: list[str] = field(default_factory=list)
    measurements: dict[str, float] = field(default_factory=dict)


class Broadlink(ExternalClientDevice):
    """Representing a Broadlink Device."""

    def __init__(
        self,
        device_config: BroadlinkConfig,
        loop: AbstractEventLoop | None = None,
        config_manager: BroadlinkConfigManager | None = None,
        driver: BaseIntegrationDriver | None = None,
    ) -> None:
        """Create instance."""
        super().__init__(
            device_config,
            loop,
            enable_watchdog=True,
            max_reconnect_attempts=10,
            config_manager=config_manager,
            driver=driver,
        )
        self._device_config: BroadlinkConfig
        self._state = BroadlinkDeviceState()
        self._operation_lock = asyncio.Lock()
        self._learning_task: asyncio.Task | None = None
        self._sensor_task: asyncio.Task | None = None

    @property
    def _broadlink_config_manager(self) -> BroadlinkConfigManager:
        """Return the integration manager without narrowing the writable base attribute."""
        if self._config_manager is None:
            raise RuntimeError("Configuration manager not initialized")
        return cast(BroadlinkConfigManager, self._config_manager)

    @property
    def supported_measurements(self) -> frozenset[str]:
        """Return supported measurements cached during setup."""
        return frozenset(self._device_config.supported_measurements).intersection(MEASUREMENT_LIMITS)

    async def _read_sensors(self) -> None:
        """Read all measurements in one bounded request, without affecting IR control."""
        if not self.supported_measurements:
            self._state.measurements = {}
            return
        readings = await read_measurements(self._client, self.log_id)
        self._state.measurements = {key: value for key, value in readings.items() if key in self.supported_measurements}

    async def _poll_sensors(self) -> None:
        """Poll slowly and defer to sends and learning sessions."""
        while True:
            await asyncio.sleep(SENSOR_POLL_INTERVAL)
            if not self.is_connected or self._operation_lock.locked():
                continue
            async with self._operation_lock:
                if not self.is_connected:
                    continue
                await self._read_sensors()
                self.push_update()

    @property
    def identifier(self) -> str:
        """Return the device identifier."""
        if not self._device_config.identifier:
            raise ValueError("Instance not initialized, no identifier available")
        return self._device_config.identifier

    @property
    def log_id(self) -> str:
        """Return a log identifier."""
        return self._device_config.name if self._device_config.name else self._device_config.identifier

    @property
    def name(self) -> str:
        """Return the device name."""
        return self._device_config.name

    @property
    def address(self) -> str:
        """Return the device IP address."""
        return self._device_config.address

    def get_state(self) -> BroadlinkDeviceState:
        """Return the shared device state for all entities to read from."""
        return self._state

    async def create_client(self) -> broadlink.Device:
        """Create and discover the Broadlink client."""
        _LOG.debug(
            "[%s] Creating Broadlink client at IP: %s",
            self.log_id,
            self.address,
        )

        # Try connecting to stored IP address first
        try:
            device = await broadlink.hello(ip_address=self._device_config.address, timeout=5)
            if device:
                return device
        except Exception as ip_err:
            _LOG.warning(
                "[%s] Failed to connect to stored IP %s: %s. Trying discovery...",
                self.log_id,
                self._device_config.address,
                ip_err,
            )

        # Fallback: try to discover device by MAC using xdiscover to exit early
        async with aclosing(broadlink.xdiscover(timeout=5)) as devices:
            async for device in devices:
                if hasattr(device, "mac") and device.mac.hex() == self.identifier:
                    _LOG.debug(
                        "[%s] Found device with matching MAC: %s",
                        self.log_id,
                        device,
                    )
                    # Update IP address if it changed
                    if hasattr(device, "host"):
                        new_ip = device.host[0]
                        if new_ip != self._device_config.address:
                            _LOG.info(
                                "[%s] Device discovered at new IP address %s (was %s), updating config",
                                self.log_id,
                                new_ip,
                                self._device_config.address,
                            )
                            self.update_config(address=new_ip)
                    return device

                await device.aclose()

        raise ConnectionError(f"Device with MAC {self.identifier} not found on network")

    async def connect_client(self) -> None:
        """Authenticate with the Broadlink device."""
        if not self._client:
            raise RuntimeError("Client not created")

        try:
            _LOG.debug("[%s] Authenticating with Broadlink device", self.log_id)
            await self._client.auth()

            # Verify we connected to the correct device by checking MAC address
            if hasattr(self._client, "mac") and self._client.mac:
                connected_mac = self._client.mac.hex()
                if connected_mac != self.identifier:
                    _LOG.error(
                        "[%s] MAC address mismatch! Expected %s, got %s",
                        self.log_id,
                        self.identifier,
                        connected_mac,
                    )
                    raise ValueError(f"MAC address mismatch: expected {self.identifier}, got {connected_mac}")

                # Check if IP address has changed
                if hasattr(self._client, "host") and self._client.host:
                    current_ip = self._client.host[0]
                    if current_ip != self._device_config.address:
                        _LOG.warning(
                            "[%s] Device IP address changed from %s to %s, updating config",
                            self.log_id,
                            self._device_config.address,
                            current_ip,
                        )
                        self.update_config(address=current_ip)

            if self.supported_measurements:
                await self._read_sensors()
                if self._sensor_task is None or self._sensor_task.done():
                    self._sensor_task = asyncio.create_task(self._poll_sensors())
            self._state.state = PowerState.ON
            _LOG.debug("[%s] Device authenticated and ready", self.log_id)
            self.reload_sources()
            self.push_update()
        except BaseException:
            await self._client.aclose()
            self._client = None
            self._state.state = PowerState.OFF
            raise

    async def disconnect_client(self) -> None:
        """Disconnect from the Broadlink device."""
        _LOG.debug("[%s] Disconnecting from Broadlink device", self.log_id)
        self._is_connected = False
        self._state.state = PowerState.OFF
        self._state.measurements = {}
        if self._sensor_task is not None:
            self._sensor_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._sensor_task
            self._sensor_task = None
        self.push_update()
        learning = self._learning_task
        if learning is not None and learning is not asyncio.current_task():
            learning.cancel()
            with suppress(asyncio.CancelledError):
                await learning
        if self._client is not None:
            await self._client.aclose()

    def check_client_connected(self) -> bool:
        """Check if the Broadlink client is connected."""
        # Check if client exists
        if self._client is None:
            return False

        # Check if state is ON
        if self._state.state != PowerState.ON:
            return False

        # Authentication is tracked by the ON state; discovery already supplies MAC.
        if not hasattr(self._client, "mac") or self._client.mac is None:
            _LOG.debug("[%s] Client exists but not authenticated (no MAC)", self.log_id)
            return False

        return True

    async def send_command(self, predefined_code: str | None = None, code: str | bytes | None = None) -> StatusCodes:
        """Send a packet, waiting for any active learning session to finish."""
        async with self._operation_lock:
            if not self.is_connected or self._client is None:
                return StatusCodes.SERVICE_UNAVAILABLE

            self._state.media_title = ""
            self._state.media_artist = ""
            self.push_update()
            device = command = ""
            try:
                if predefined_code:
                    device, command = predefined_code.split(":")
                    stored = self._broadlink_config_manager.get_code(self.identifier, device.lower(), command.lower())
                    if not stored:
                        self.emit(device, command, "Not Found")
                        return StatusCodes.NOT_FOUND
                    code = b64decode(stored)
                # Raw packets are bytes; human-readable IR formats are converted by entities.
                if not isinstance(code, bytes) or not code:
                    return StatusCodes.BAD_REQUEST
            except (ValueError, TypeError):
                return StatusCodes.BAD_REQUEST

            for attempt in range(2):
                try:
                    await self._client.send_data(code)
                    if predefined_code:
                        self.emit(
                            device,
                            command,
                            "Sent" if attempt == 0 else "Sent (after reconnect)",
                        )
                    return StatusCodes.OK
                except (BroadlinkException, OSError) as err:
                    _LOG.warning("[%s] Send failed: %s", self.log_id, err)
                    # An explicit disconnect must not be undone by an in-flight send.
                    if not self.is_connected:
                        return StatusCodes.SERVICE_UNAVAILABLE
                    if attempt == 0:
                        await self.disconnect()
                        if await self.connect() and self._client is not None:
                            continue
                    break
            if predefined_code:
                self.emit(device, command, "Error")
            return StatusCodes.SERVER_ERROR

    async def _cancel_learning(self, client: rmmini) -> None:
        """Bound best-effort cleanup without hiding a learning error or cancellation."""
        try:
            async with asyncio.timeout(2):
                await client.cancel_learning()
        except (BroadlinkException, OSError, TimeoutError) as err:
            _LOG.debug("[%s] Could not cancel learning: %s", self.log_id, err)

    async def _read_learned_code(self, client: rmmini, device: str, command: str, interval: float) -> StatusCodes:
        """Poll and store the device packet unchanged for subsequent replay."""
        while True:
            await asyncio.sleep(interval)
            try:
                code = await client.check_data()
            except (ReadError, StorageError):
                continue
            if not code:
                continue
            status = self._broadlink_config_manager.append_code(
                self.identifier,
                device.lower(),
                command.lower(),
                b64encode(code).decode("utf8"),
            )
            self.reload_sources()
            self.emit(device, command, status, include_source_list=True)
            return StatusCodes.OK

    async def learn_ir_command(self, input: str) -> StatusCodes:
        """Learn one IR packet, serializing the entire session with sends."""
        parts = input.split(":")
        if len(parts) != 4 or not all(parts):
            return StatusCodes.BAD_REQUEST
        _, _, device, command = parts
        async with self._operation_lock:
            client = self._client
            if not self.is_connected or client is None:
                return StatusCodes.SERVICE_UNAVAILABLE
            self.emit(device, command, "Press the button on the remote...")
            self._learning_task = asyncio.current_task()
            try:
                async with asyncio.timeout(LEARNING_TIMEOUT.total_seconds()):
                    await client.enter_learning()
                    return await self._read_learned_code(client, device, command, 1)
            except TimeoutError:
                self.emit(device, command, "Timeout", include_source_list=True)
                return StatusCodes.TIMEOUT
            except (BroadlinkException, OSError) as err:
                _LOG.error("[%s] IR learning failed: %s", self.log_id, err)
                return StatusCodes.SERVER_ERROR
            finally:
                try:
                    await self._cancel_learning(client)
                finally:
                    self._learning_task = None

    async def learn_rf_command(self, input: str) -> StatusCodes:
        """Sweep for a carrier if needed, then learn one RF packet."""
        parts = input.split(":")
        if len(parts) not in (4, 5) or not all(parts):
            return StatusCodes.BAD_REQUEST
        _, _, device, command = parts[:4]
        try:
            frequency = float(parts[4]) if len(parts) == 5 else None
            if frequency is not None and not 0 < frequency < float("inf"):
                return StatusCodes.BAD_REQUEST
        except ValueError:
            return StatusCodes.BAD_REQUEST

        async with self._operation_lock:
            client = self._client
            if not self.is_connected or client is None:
                return StatusCodes.SERVICE_UNAVAILABLE
            if not hasattr(client, "find_rf_packet"):
                return StatusCodes.BAD_REQUEST
            self._learning_task = asyncio.current_task()
            try:
                if frequency is None:
                    self.emit(device, command, "Hold the button on the remote...")
                    async with asyncio.timeout(LEARNING_TIMEOUT.total_seconds()):
                        await asyncio.sleep(2)
                        await client.sweep_frequency()
                        while True:
                            await asyncio.sleep(2)
                            found, frequency = await client.check_frequency()
                            if found:
                                self.emit(device, command, f"Found frequency: {frequency} MHz")
                                await client.cancel_sweep_frequency()
                                break
                            self.emit(device, command, f"Detecting frequency: {frequency} MHz")
                    await asyncio.sleep(2)

                self.emit(device, command, f"Single press the button: ({frequency} MHz)")
                async with asyncio.timeout(LEARNING_TIMEOUT.total_seconds()):
                    await client.find_rf_packet(frequency=frequency)
                    return await self._read_learned_code(client, device, command, 2)
            except TimeoutError:
                self.emit(device, command, "Timeout", include_source_list=True)
                return StatusCodes.TIMEOUT
            except (BroadlinkException, OSError) as err:
                _LOG.error("[%s] RF learning failed: %s", self.log_id, err)
                return StatusCodes.SERVER_ERROR
            finally:
                try:
                    await self._cancel_learning(client)
                finally:
                    self._learning_task = None

    async def remove_command(self, input: str) -> StatusCodes:
        """Remove a command."""
        command = ""
        device = input
        if ":" in input:
            device, command = input.split(":")
        status = self._broadlink_config_manager.remove_code(self.identifier, device.lower(), command.lower())

        self._state.media_title = f"{device}:{command}"
        self._state.media_artist = status

        self.reload_sources()
        self.push_update()
        return StatusCodes.OK

    def reload_sources(self) -> None:
        """Reload the sources for the device."""
        _LOG.debug("[%s] Reloading sources for device", self.log_id)
        source_list = []
        for name, command in self._device_config.data.items():
            for cmd_name in command:
                source_list.append(f"{name}:{cmd_name}")
        self._state.source_list = source_list

    def emit(self, device: str, command: str, message: str, include_source_list: bool = False) -> None:
        """Emit an event."""
        self._state.media_title = f"{device}:{command}"
        self._state.media_artist = message
        self.push_update()
