"""Verify model-dependent sensors and conservative polling without network access."""

import asyncio
import json
import sys
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "intg-broadlink"))

from broadlink_async.exceptions import StorageError
from broadlink_async.remote import rm4mini, rm4pro, rm5plus, rmmini, rmminib, rmpro
from test_broadlink_async import setup
from ucapi import sensor
from ucapi.media_player import States

from config_manager import BroadlinkConfig, BroadlinkConfigManager
from measurements import read_measurements
from rm import Broadlink
from sensor import create_sensor_entities


class SensorTests(unittest.IsolatedAsyncioTestCase):
    """Exercise capability probing, availability, and polling lifecycle."""

    def setUp(self):
        self.config = BroadlinkConfig("aabbccddeeff", "Living room", "192.0.2.1", {})
        self.device = Broadlink(self.config, config_manager=Mock())
        self.device.push_update = Mock()

    async def asyncTearDown(self):
        await self.device.disconnect()

    def make_client(self, model, readings=None):
        """Constrain the mock to the actual installed model API."""
        client = Mock(spec=model)
        client.mac = bytes.fromhex(self.config.identifier)
        client.host = (self.config.address, 80)
        if hasattr(client, "check_sensors"):
            client.check_sensors.return_value = readings
        self.device._client = client
        return client

    async def run_setup(self, client, existing=None):
        """Detect capabilities through the real setup query."""
        flow = object.__new__(setup.BroadlinkSetupFlow)
        flow._add_mode = False
        flow.config = Mock()
        flow.config.get.return_value = existing
        client.name = "Living room"

        async def discover(**kwargs):
            yield client

        with patch.object(setup.broadlink, "xdiscover", discover):
            config = await flow.query_device({"address": self.config.address})
        self.assertIsInstance(config, BroadlinkConfig)
        self.device._device_config = config
        return config

    async def test_models_advertise_only_returned_measurements(self):
        for model, readings, expected in (
            (rmmini, None, set()),
            (rmminib, None, set()),
            (rm5plus, None, set()),
            (rmpro, {"temperature": 21.5}, {"temperature"}),
            (
                rm4mini,
                {"temperature": 22.1, "humidity": 43},
                {"temperature", "humidity"},
            ),
            (rm4pro, {"temperature": 22.1}, {"temperature"}),
        ):
            with self.subTest(model=model.__name__):
                client = self.make_client(model, readings)
                config = await self.run_setup(client)
                self.assertEqual(config.supported_measurements, sorted(expected))
                if hasattr(client, "check_sensors"):
                    client.check_sensors.reset_mock()
                await self.device.connect_client()
                if hasattr(client, "check_sensors"):
                    self.assertEqual(client.check_sensors.await_count, int(bool(expected)))
                self.assertEqual(set(self.device.get_state().measurements), expected)
                self.assertEqual(self.device.supported_measurements, expected)
                entities = create_sensor_entities(self.config, self.device)
                self.assertEqual({entity.device_class for entity in entities}, expected)
                for entity in entities:
                    self.assertEqual(
                        entity.id,
                        f"sensor.{self.config.identifier}.{entity.device_class}",
                    )
                self.assertEqual(self.device._sensor_task is not None, bool(expected))
                await self.device.disconnect()

    async def test_missing_accessory_does_not_advertise_or_poll(self):
        client = self.make_client(rm4pro)
        client.check_sensors.side_effect = StorageError()
        await self.run_setup(client)
        await self.device.connect_client()
        self.assertEqual(create_sensor_entities(self.config, self.device), [])
        self.assertIsNone(self.device._sensor_task)
        self.assertEqual(self.device.get_state().state, States.ON)

    async def test_invalid_measurements_are_filtered_but_zero_is_valid(self):
        client = self.make_client(rm4pro)
        for readings, expected in (
            ({"temperature": 0, "humidity": 0}, {"temperature": 0.0, "humidity": 0.0}),
            ({"temperature": float("nan"), "humidity": 101}, {}),
            ({"temperature": float("inf"), "humidity": True}, {}),
            ({"temperature": None, "humidity": "50"}, {}),
            ({"temperature": 20, "unsupported": 42}, {"temperature": 20.0}),
        ):
            client.check_sensors.return_value = readings
            self.assertEqual(await read_measurements(client, "Test"), expected)

    async def test_setup_timeout_caches_no_sensors_without_failing_setup(self):
        client = self.make_client(rm4pro)

        async def blocked_read():
            await asyncio.Event().wait()

        client.check_sensors.side_effect = blocked_read
        with patch("measurements.SENSOR_READ_TIMEOUT", 0.001):
            config = await self.run_setup(client)
        self.assertEqual(config.supported_measurements, [])
        client.aclose.assert_awaited_once()

    async def test_cached_connection_bounds_sensor_read_and_still_connects(self):
        client = self.make_client(rm4pro)
        self.config.supported_measurements = ["temperature", "humidity"]

        async def blocked_read():
            await asyncio.Event().wait()

        client.check_sensors.side_effect = blocked_read
        with (
            patch.object(self.device, "create_client", AsyncMock(return_value=client)),
            patch("measurements.SENSOR_READ_TIMEOUT", 0.001),
        ):
            self.assertTrue(await asyncio.wait_for(self.device.connect(), timeout=0.1))
        client.check_sensors.assert_awaited_once()
        self.assertEqual(len(create_sensor_entities(self.config, self.device)), 2)
        self.assertTrue(self.device.is_connected)
        self.assertIsNotNone(self.device._sensor_task)

    async def test_empty_cache_skips_startup_read_even_when_model_has_sensors(self):
        client = self.make_client(rm4pro, {"temperature": 21, "humidity": 45})
        await self.device.connect_client()
        client.check_sensors.assert_not_awaited()
        self.assertIsNone(self.device._sensor_task)
        self.assertEqual(self.device.get_state().measurements, {})

    async def test_startup_and_wake_refresh_only_cached_measurements(self):
        client = self.make_client(rm4pro, {"temperature": 21, "humidity": 45})
        self.config.supported_measurements = ["temperature"]
        await self.device.connect_client()
        self.assertEqual(self.device.get_state().measurements, {"temperature": 21})
        await self.device.disconnect()
        client.check_sensors.return_value = {"temperature": 23, "humidity": 50}
        self.device._client = client
        await self.device.connect_client()
        self.assertEqual(self.device.get_state().measurements, {"temperature": 23})
        self.assertEqual(client.check_sensors.await_count, 2)
        self.assertEqual(self.config.supported_measurements, ["temperature"])

    async def test_sensor_becomes_unavailable_on_read_failure_and_recovers(self):
        client = self.make_client(rmpro, {"temperature": 21})
        self.config.supported_measurements = ["temperature"]
        await self.device.connect_client()
        self.device._is_connected = True
        entity = create_sensor_entities(self.config, self.device)[0]
        entity.update = Mock()
        await self.device._read_sensors()
        await entity.sync_state()
        self.assertEqual(entity.options[sensor.Options.NATIVE_UNIT], "°C")
        self.assertEqual(entity.update.call_args.args[0][sensor.Attributes.VALUE], 21)
        client.check_sensors.side_effect = StorageError()
        await self.device._read_sensors()
        await entity.sync_state()
        self.assertEqual(
            entity.update.call_args.args[0],
            {sensor.Attributes.STATE: sensor.States.UNAVAILABLE},
        )
        client.check_sensors.side_effect = None
        await self.device._read_sensors()
        await entity.sync_state()
        self.assertEqual(entity.update.call_args.args[0][sensor.Attributes.STATE], sensor.States.ON)
        await self.device.disconnect()
        await entity.sync_state()
        self.assertEqual(
            entity.update.call_args.args[0],
            {sensor.Attributes.STATE: sensor.States.UNAVAILABLE},
        )

    async def test_polling_waits_five_minutes_and_skips_busy_or_disconnected_device(
        self,
    ):
        client = self.make_client(rmpro, {"temperature": 21})
        self.config.supported_measurements = ["temperature"]
        self.device._state.state = States.ON
        self.device._is_connected = True
        for busy, connected in ((True, True), (False, False), (False, True)):
            self.device._is_connected = connected
            if busy:
                await self.device._operation_lock.acquire()
            client.check_sensors.reset_mock()
            with patch(
                "rm.asyncio.sleep",
                AsyncMock(side_effect=[None, asyncio.CancelledError]),
            ) as sleep:
                with self.assertRaises(asyncio.CancelledError):
                    await self.device._poll_sensors()
                sleep.assert_awaited_with(300)
            self.assertEqual(client.check_sensors.await_count, int(connected and not busy))
            if busy:
                self.device._operation_lock.release()

    async def test_reconnect_replaces_polling_task_and_retains_known_capabilities(self):
        client = self.make_client(rm4pro, {"temperature": 21, "humidity": 45})
        self.config.supported_measurements = ["temperature", "humidity"]
        await self.device.connect_client()
        first = self.device._sensor_task
        await self.device.disconnect()
        self.assertTrue(first.cancelled())
        self.assertEqual(self.device.get_state().measurements, {})
        self.device._client = client
        client.check_sensors.side_effect = StorageError()
        await self.device.connect_client()
        self.assertIsNot(self.device._sensor_task, first)
        self.assertEqual(self.device.supported_measurements, {"temperature", "humidity"})
        self.assertEqual(client.check_sensors.await_count, 2)

    async def test_setup_refresh_preserves_codes_credentials_and_name(self):
        self.config.data = {"tv": {"power": "saved packet"}}
        self.config.remote_address = "http://192.0.2.2"
        self.config.remote_api_key = "saved key"
        self.config.name = "Custom name"
        client = self.make_client(rmpro, {"temperature": 21})
        refreshed = await self.run_setup(client, existing=self.config)
        self.assertEqual(refreshed.data, self.config.data)
        self.assertEqual(refreshed.remote_address, self.config.remote_address)
        self.assertEqual(refreshed.remote_api_key, self.config.remote_api_key)
        self.assertEqual(refreshed.name, "Custom name")
        self.assertEqual(refreshed.supported_measurements, ["temperature"])

    async def test_capabilities_survive_config_file_roundtrip_and_legacy_configs_load(
        self,
    ):
        client = self.make_client(rmpro, {"temperature": 21})
        config = await self.run_setup(client)
        with tempfile.TemporaryDirectory() as directory:
            manager = BroadlinkConfigManager(directory, config_class=BroadlinkConfig)
            manager.add_or_update(config)
            self.assertTrue(manager.store())
            restored = BroadlinkConfigManager(directory, config_class=BroadlinkConfig)
            self.assertTrue(restored.load())
            saved = restored.get(config.identifier)
            self.assertEqual(saved.supported_measurements, ["temperature"])
            device = Broadlink(saved, config_manager=restored)
            self.assertEqual(device.supported_measurements, {"temperature"})
            legacy = asdict(config)
            legacy.pop("supported_measurements")
            # Use the same JSON deserialization as existing installations.
            old_config = restored.deserialize_device(json.loads(json.dumps(legacy)))
            self.assertEqual(old_config.supported_measurements, [])
            old_device = Broadlink(old_config, config_manager=restored)
            self.assertEqual(create_sensor_entities(old_config, old_device), [])

    async def test_disconnect_cancels_inflight_poll_before_closing_client(self):
        client = self.make_client(rmpro, {"temperature": 21})
        self.config.supported_measurements = ["temperature"]
        self.device._state.state = States.ON
        self.device._is_connected = True
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def blocked_read():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        async def close_client():
            self.assertTrue(cancelled.is_set())

        client.check_sensors.side_effect = blocked_read
        client.aclose.side_effect = close_client
        with patch("rm.asyncio.sleep", AsyncMock()):
            task = asyncio.create_task(self.device._poll_sensors())
            self.device._sensor_task = task
            await asyncio.wait_for(started.wait(), timeout=1)
            await self.device.disconnect()
        self.assertTrue(task.cancelled())
        self.assertFalse(self.device._operation_lock.locked())
        self.assertEqual(self.device.get_state().measurements, {})


if __name__ == "__main__":
    unittest.main()
