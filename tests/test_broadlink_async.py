"""Regression tests for async Broadlink operations without network access."""

import asyncio
import importlib.util
import socket
import sys
import unittest
from base64 import b64encode
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "intg-broadlink"))

from broadlink_async.exceptions import (
    AuthorizationError,
    EndpointClosedError,
    NetworkTimeoutError,
    ReadError,
    StorageError,
)
from broadlink_async.remote import rm4pro
from ucapi import SetupError, StatusCodes, media_player
from ucapi.media_player import States
from ucapi.remote import Commands

from config_manager import BroadlinkConfig
from discover import BroadlinkDiscovery
from ir_emitter import BroadlinkIREmitter
from media_player import BroadlinkMediaPlayer
from remote import BroadlinkRemote
from rm import Broadlink

# Avoid a name collision with packaging's top-level setup module.
_spec = importlib.util.spec_from_file_location(
    "broadlink_setup", Path(__file__).resolve().parents[1] / "intg-broadlink/setup.py"
)
setup = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(setup)

MAC = bytes.fromhex("aabbccddeeff")
PACKET = bytes.fromhex("2600040011220d05")


def client(mac=MAC, address="192.0.2.1"):
    """Use async mocks constrained to the installed RM4 Pro API."""
    obj = Mock(spec=rm4pro)
    obj.mac = mac
    obj.host = (address, 80)
    obj.name = "RM4 Pro"
    obj.type = "RM4PRO"
    obj.auth.return_value = True
    obj.check_data.return_value = PACKET
    obj.check_frequency.return_value = (True, 433.92)
    obj.check_sensors.return_value = {}
    return obj


class AsyncBroadlinkTests(unittest.IsolatedAsyncioTestCase):
    """Exercise real wrapper lifecycle and handlers with fake UDP clients."""

    async def asyncSetUp(self):
        self.network = patch.object(
            socket.socket,
            "connect",
            side_effect=AssertionError("Unexpected network access"),
        )
        self.network.start()
        self.addCleanup(self.network.stop)
        # Bind/sendto guards cover discovery and unconnected UDP transports too.
        for method in ("bind", "sendto", "connect_ex"):
            guard = patch.object(
                socket.socket,
                method,
                side_effect=AssertionError("Unexpected network access"),
            )
            guard.start()
            self.addCleanup(guard.stop)
        self.config = BroadlinkConfig(MAC.hex(), "Broadlink", "192.0.2.1", {})
        self.manager = Mock()
        self.manager.get_code.return_value = b64encode(PACKET).decode()
        self.manager.append_code.return_value = "Learned"
        self.device = Broadlink(self.config, config_manager=self.manager)
        self.device.push_update = Mock()
        self.client = client()
        self.device._client = self.client
        self.device._is_connected = True
        self.device._state.state = States.ON

    async def test_discovery_uses_response_metadata_and_closes_probes(self):
        other = client(mac=bytes(6), address="192.0.2.2")
        with patch("discover.broadlink.discover", AsyncMock(return_value=[self.client, other])) as discover:
            result = await BroadlinkDiscovery(timeout=2).discover()
        discover.assert_awaited_once_with(timeout=2)
        self.assertEqual([d.identifier for d in result], [MAC.hex(), bytes(6).hex()])
        self.assertEqual(result[0].address, "192.0.2.1")
        self.client.hello.assert_not_called()
        self.client.aclose.assert_awaited_once()
        other.aclose.assert_awaited_once()

    async def test_direct_connection_authenticates_and_closes(self):
        self.device._client = None
        self.device._is_connected = False
        self.device._state.state = States.OFF
        with patch("rm.broadlink.hello", AsyncMock(return_value=self.client)) as hello:
            self.assertTrue(await self.device.connect())
        hello.assert_awaited_once_with(ip_address="192.0.2.1", timeout=5)
        self.client.auth.assert_awaited_once()
        await self.device.disconnect()
        self.client.aclose.assert_awaited_once()
        self.assertIsNone(self.device._client)
        self.assertFalse(self.device.is_connected)

    async def test_discovery_fallback_closes_generator_and_skips_other_mac(self):
        closed = asyncio.Event()
        other = client(mac=bytes(6))
        matched = client(address="192.0.2.3")

        async def discover(**kwargs):
            try:
                yield other
                yield matched
                self.fail("Discovery should stop on the matching device")
            finally:
                closed.set()

        self.device.update_config = Mock()
        with (
            patch("rm.broadlink.hello", AsyncMock(side_effect=NetworkTimeoutError())),
            patch("rm.broadlink.xdiscover", discover),
        ):
            self.assertIs(await self.device.create_client(), matched)
        self.assertTrue(closed.is_set())
        other.aclose.assert_awaited_once()
        matched.aclose.assert_not_called()
        self.device.update_config.assert_called_once_with(address="192.0.2.3")

    async def test_authentication_failure_closes_client(self):
        self.client.auth.side_effect = AuthorizationError()
        with self.assertRaises(AuthorizationError):
            await self.device.connect_client()
        self.client.aclose.assert_awaited_once()
        self.assertIsNone(self.device._client)
        self.assertEqual(self.device.get_state().state, States.OFF)

    async def test_mac_mismatch_closes_client(self):
        self.client.mac = bytes(6)
        with self.assertRaisesRegex(ValueError, "MAC address mismatch"):
            await self.device.connect_client()
        self.client.aclose.assert_awaited_once()
        self.assertIsNone(self.device._client)

    async def test_setup_authenticates_and_closes_probe_and_generator(self):
        flow = object.__new__(setup.BroadlinkSetupFlow)
        flow._add_mode = False
        flow.config = Mock()
        flow.config.get.return_value = None
        closed = asyncio.Event()

        async def discover(**kwargs):
            try:
                yield self.client
            finally:
                closed.set()

        with patch.object(setup.broadlink, "xdiscover", discover):
            result = await flow.query_device({"address": "192.0.2.1"})
        self.assertIsInstance(result, BroadlinkConfig)
        self.assertEqual(result.identifier, MAC.hex())
        self.client.auth.assert_awaited_once()
        self.client.aclose.assert_awaited_once()
        self.assertTrue(closed.is_set())

    async def test_setup_fallback_auth_failure_closes_probe(self):
        flow = object.__new__(setup.BroadlinkSetupFlow)
        self.client.auth.side_effect = AuthorizationError()

        async def empty(**kwargs):
            if False:
                yield

        with (
            patch.object(setup.broadlink, "xdiscover", empty),
            patch.object(setup.broadlink, "hello", AsyncMock(return_value=self.client)) as hello,
        ):
            result = await flow.query_device({"address": "192.0.2.1"})
        self.assertIsInstance(result, SetupError)
        hello.assert_awaited_once_with(ip_address="192.0.2.1", timeout=5)
        self.client.aclose.assert_awaited_once()

    async def test_setup_cancellation_closes_probe(self):
        flow = object.__new__(setup.BroadlinkSetupFlow)
        self.client.auth.side_effect = asyncio.CancelledError

        async def discover(**kwargs):
            yield self.client

        with patch.object(setup.broadlink, "xdiscover", discover):
            with self.assertRaises(asyncio.CancelledError):
                await flow.query_device({"address": "192.0.2.1"})
        self.client.aclose.assert_awaited_once()

    async def test_saved_packet_is_replayed_unchanged(self):
        result = await self.device.send_command(predefined_code="TV:POWER")
        self.assertEqual(result, StatusCodes.OK)
        self.client.send_data.assert_awaited_once_with(PACKET)
        self.manager.get_code.assert_called_once_with(MAC.hex(), "tv", "power")

    async def test_send_reconnects_and_retries_once(self):
        replacement = client()
        self.client.send_data.side_effect = AuthorizationError()
        with patch("rm.broadlink.hello", AsyncMock(return_value=replacement)):
            result = await self.device.send_command(code=PACKET)
        self.assertEqual(result, StatusCodes.OK)
        self.client.send_data.assert_awaited_once_with(PACKET)
        self.client.aclose.assert_awaited_once()
        replacement.auth.assert_awaited_once()
        replacement.send_data.assert_awaited_once_with(PACKET)

    async def test_send_reports_second_failure_without_another_retry(self):
        replacement = client()
        self.client.send_data.side_effect = OSError("Offline")
        replacement.send_data.side_effect = NetworkTimeoutError()
        with patch("rm.broadlink.hello", AsyncMock(return_value=replacement)) as hello:
            result = await self.device.send_command(predefined_code="tv:power")
        self.assertEqual(result, StatusCodes.SERVER_ERROR)
        self.assertEqual(self.client.send_data.await_count + replacement.send_data.await_count, 2)
        hello.assert_awaited_once()

    async def test_send_reports_failed_reconnection(self):
        self.client.send_data.side_effect = OSError("Offline")
        self.device.connect = AsyncMock(return_value=False)
        self.assertEqual(await self.device.send_command(code=PACKET), StatusCodes.SERVER_ERROR)
        self.client.send_data.assert_awaited_once()

    async def test_explicit_disconnect_does_not_trigger_send_reconnection(self):
        started = asyncio.Event()
        closed = asyncio.Event()

        async def send_data(packet):
            started.set()
            await closed.wait()
            raise EndpointClosedError()

        async def close():
            closed.set()

        self.client.send_data.side_effect = send_data
        self.client.aclose.side_effect = close
        self.device.connect = AsyncMock()
        sending = asyncio.create_task(self.device.send_command(code=PACKET))
        await asyncio.wait_for(started.wait(), 1)
        await self.device.disconnect()
        self.assertEqual(await asyncio.wait_for(sending, 1), StatusCodes.SERVICE_UNAVAILABLE)
        self.device.connect.assert_not_called()
        self.assertIsNone(self.device._client)

    async def test_disconnected_or_invalid_send_does_not_transmit(self):
        self.assertEqual(await self.device.send_command(code="invalid"), StatusCodes.BAD_REQUEST)
        self.manager.get_code.return_value = None
        self.assertEqual(
            await self.device.send_command(predefined_code="tv:missing"),
            StatusCodes.NOT_FOUND,
        )
        self.device._is_connected = False
        self.assertEqual(await self.device.send_command(code=PACKET), StatusCodes.SERVICE_UNAVAILABLE)
        self.client.send_data.assert_not_called()

    async def test_ir_learning_polls_and_stores_original_packet(self):
        self.client.check_data.side_effect = [ReadError(), StorageError(), b"", PACKET]
        with patch("rm.asyncio.sleep", AsyncMock()):
            result = await self.device.learn_ir_command("LEARN:IR:TV:POWER")
        self.assertEqual(result, StatusCodes.OK)
        self.client.enter_learning.assert_awaited_once()
        self.assertEqual(self.client.check_data.await_count, 4)
        self.manager.append_code.assert_called_once_with(MAC.hex(), "tv", "power", b64encode(PACKET).decode())
        self.client.cancel_learning.assert_awaited_once()

    async def test_rf_learning_sweeps_then_learns(self):
        self.client.check_frequency.side_effect = [(False, 0), (True, 433.92)]
        with patch("rm.asyncio.sleep", AsyncMock()):
            result = await self.device.learn_rf_command("LEARN:RF:FAN:ON")
        self.assertEqual(result, StatusCodes.OK)
        self.client.sweep_frequency.assert_awaited_once()
        self.assertEqual(self.client.check_frequency.await_count, 2)
        self.client.cancel_sweep_frequency.assert_awaited_once()
        self.client.find_rf_packet.assert_awaited_once_with(frequency=433.92)
        self.client.check_data.assert_awaited_once()
        self.client.cancel_learning.assert_awaited_once()

    async def test_rf_learning_with_frequency_skips_sweep(self):
        with patch("rm.asyncio.sleep", AsyncMock()):
            result = await self.device.learn_rf_command("LEARN:RF:FAN:ON:315.0")
        self.assertEqual(result, StatusCodes.OK)
        self.client.sweep_frequency.assert_not_called()
        self.client.find_rf_packet.assert_awaited_once_with(frequency=315.0)

    async def test_learning_timeouts_cancel_device(self):
        for command in ("LEARN:IR:TV:POWER", "LEARN:RF:FAN:ON", "LEARN:RF:FAN:ON:315"):
            with (
                self.subTest(command=command),
                patch("rm.LEARNING_TIMEOUT", timedelta(seconds=0)),
            ):
                method = self.device.learn_ir_command if ":IR:" in command else self.device.learn_rf_command
                self.assertEqual(await method(command), StatusCodes.TIMEOUT)
                self.assertFalse(self.device._operation_lock.locked())
        self.assertEqual(self.client.cancel_learning.await_count, 3)
        self.manager.append_code.assert_not_called()

    async def test_learning_failure_still_cancels_and_preserves_status(self):
        self.client.enter_learning.side_effect = AuthorizationError()
        self.client.cancel_learning.side_effect = OSError("Unreachable")
        self.assertEqual(
            await self.device.learn_ir_command("LEARN:IR:TV:POWER"),
            StatusCodes.SERVER_ERROR,
        )
        self.client.cancel_learning.assert_awaited_once()
        self.assertFalse(self.device._operation_lock.locked())

    async def test_cancelling_learning_unblocks_waiting_send(self):
        started = asyncio.Event()

        async def wait_for_code():
            started.set()
            await asyncio.Future()

        self.client.check_data.side_effect = wait_for_code
        # Speed up only the learning poll; use events for task ordering.
        real_sleep = asyncio.sleep

        async def fast_sleep(_):
            await real_sleep(0)

        with patch("rm.asyncio.sleep", fast_sleep):
            learning = asyncio.create_task(self.device.learn_ir_command("LEARN:IR:TV:POWER"))
            await asyncio.wait_for(started.wait(), 1)
            sending = asyncio.create_task(self.device.send_command(code=PACKET))
            await real_sleep(0)
            self.client.send_data.assert_not_called()
            learning.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await learning
            self.assertEqual(await asyncio.wait_for(sending, 1), StatusCodes.OK)
        self.client.cancel_learning.assert_awaited_once()
        self.client.send_data.assert_awaited_once_with(PACKET)

    async def test_disconnect_cancels_learning_before_closing_socket(self):
        started = asyncio.Event()

        async def enter_learning():
            started.set()
            await asyncio.Future()

        self.client.enter_learning.side_effect = enter_learning
        learning = asyncio.create_task(self.device.learn_ir_command("LEARN:IR:TV:POWER"))
        await asyncio.wait_for(started.wait(), 1)
        await self.device.disconnect()
        self.assertTrue(learning.cancelled())
        self.assertIsNone(self.device._learning_task)
        self.client.cancel_learning.assert_awaited_once()
        self.client.aclose.assert_awaited_once()
        self.assertIsNone(self.device._client)
        self.assertEqual(await self.device.send_command(code=PACKET), StatusCodes.SERVICE_UNAVAILABLE)

    async def test_two_learning_sessions_do_not_overlap(self):
        started = asyncio.Event()

        async def enter_learning():
            started.set()
            await asyncio.Future()

        self.client.enter_learning.side_effect = enter_learning
        first = asyncio.create_task(self.device.learn_ir_command("LEARN:IR:TV:POWER"))
        await asyncio.wait_for(started.wait(), 1)
        second = asyncio.create_task(self.device.learn_rf_command("LEARN:RF:FAN:ON:315"))
        await asyncio.sleep(0)
        self.client.find_rf_packet.assert_not_called()
        second.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await second
        # Cancelling a queued session must not cancel the one already learning.
        self.client.cancel_learning.assert_not_called()
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        self.client.cancel_learning.assert_awaited_once()

    async def test_rf_poll_failure_and_timeout_cleanup(self):
        for error, expected in (
            (AuthorizationError(), StatusCodes.SERVER_ERROR),
            (TimeoutError(), StatusCodes.TIMEOUT),
        ):
            with self.subTest(error=type(error).__name__):
                self.client.check_frequency.side_effect = error
                with patch("rm.asyncio.sleep", AsyncMock()):
                    result = await self.device.learn_rf_command("LEARN:RF:FAN:ON")
                self.assertEqual(result, expected)
        self.assertEqual(self.client.cancel_learning.await_count, 2)
        self.client.find_rf_packet.assert_not_called()

    async def test_invalid_learning_input_does_not_contact_device(self):
        for value in (
            "LEARN:RF:FAN:ON:bad",
            "LEARN:RF:FAN:ON:nan",
            "LEARN:RF:FAN:ON:-1",
            "LEARN:RF:FAN",
        ):
            self.assertEqual(await self.device.learn_rf_command(value), StatusCodes.BAD_REQUEST)
        self.assertEqual(await self.device.learn_ir_command("LEARN:IR:TV"), StatusCodes.BAD_REQUEST)
        self.client.enter_learning.assert_not_called()
        self.client.find_rf_packet.assert_not_called()

    async def test_remote_propagates_learning_and_sending_failures(self):
        remote = BroadlinkRemote(self.config, self.device)
        self.device.learn_ir_command = AsyncMock(return_value=StatusCodes.TIMEOUT)
        self.device.learn_rf_command = AsyncMock(return_value=StatusCodes.SERVER_ERROR)
        self.device.send_command = AsyncMock(return_value=StatusCodes.SERVICE_UNAVAILABLE)
        for command, expected in (
            ("LEARN:IR:TV:POWER", StatusCodes.TIMEOUT),
            ("LEARN:RF:FAN:ON", StatusCodes.SERVER_ERROR),
            ("SEND:TV:POWER", StatusCodes.SERVICE_UNAVAILABLE),
        ):
            with self.subTest(command=command):
                self.assertEqual(
                    await remote.command_handler(remote, Commands.SEND_CMD, {"command": command}),
                    expected,
                )

    async def test_remote_repeat_is_applied_once_and_sequence_stops_on_failure(self):
        remote = BroadlinkRemote(self.config, self.device)
        self.device.send_command = AsyncMock(return_value=StatusCodes.OK)
        self.assertEqual(
            await remote.command_handler(remote, Commands.SEND_CMD, {"command": "TV:POWER", "repeat": "3"}),
            StatusCodes.OK,
        )
        self.assertEqual(self.device.send_command.await_count, 3)
        self.device.send_command.reset_mock()
        self.device.send_command.side_effect = [
            StatusCodes.OK,
            StatusCodes.SERVER_ERROR,
        ]
        self.assertEqual(
            await remote.command_handler(
                remote,
                Commands.SEND_CMD_SEQUENCE,
                {"sequence": ["TV:POWER", "TV:INPUT", "TV:OFF"]},
            ),
            StatusCodes.SERVER_ERROR,
        )
        self.assertEqual(self.device.send_command.await_count, 2)

    async def test_other_entities_propagate_send_failures(self):
        self.device.send_command = AsyncMock(return_value=StatusCodes.SERVER_ERROR)
        player = BroadlinkMediaPlayer(self.config, self.device)
        result = await player.media_player_cmd_handler(
            player, media_player.Commands.SELECT_SOURCE, {"source": "tv:power"}
        )
        self.assertEqual(result, StatusCodes.SERVER_ERROR)
        emitter = BroadlinkIREmitter(self.config, self.device)
        result = await emitter.command_handler(emitter, "send_ir", {"code": "2600040011220d05"})
        self.assertEqual(result, StatusCodes.SERVER_ERROR)


if __name__ == "__main__":
    unittest.main()
