import logging
import logging.handlers
import unittest
from unittest.mock import patch

from pyvuepro import RpcSession, RpcTimeout, TransportError, VuePro
from pyvuepro.constants import FUNCTION

from .fakes import MockBluetoothTransport


class RpcLoggingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.transport = MockBluetoothTransport()
        self.camera = VuePro(self.transport, settle_delay=0, timeout=0.1)
        await self.camera.__aenter__()

    async def asyncTearDown(self):
        await self.camera.close()

    async def test_debug_logs_function_hex_payload_response_and_monotonic_duration(
        self,
    ):
        with self.assertLogs("pyvuepro.rpc", level="DEBUG") as logs:
            with patch(
                "pyvuepro.rpc.monotonic", side_effect=[20, 20.125, 20.125, 20.5]
            ):
                await self.camera.set_contrast(64, verify=False)
                self.assertEqual(await self.camera.get_contrast(), 64)
        self.assertEqual(
            [record.getMessage() for record in logs.records],
            [
                "RPC W_TAU_CONTRAST request payload=40",
                "RPC W_TAU_CONTRAST response=00 elapsed=0.125s",
                "RPC R_TAU_CONTRAST request payload=<none>",
                "RPC R_TAU_CONTRAST response=40 elapsed=0.375s",
            ],
        )

    async def test_debug_redacts_identity_datetime_location_and_unknown_payloads(self):
        private = {
            "PART_NUMBER": b"private-mock-part",
            "SERIAL_NUMBER": b"private-mock-serial",
            "FW_VERSION": b"private-mock-firmware",
            "FW_UPGRADE_VERSION": b"private-mock-upgrade",
            "DATETIME": b"26120312000000-0800",
            "GPS_LOCATION": b"private-mock-coordinates",
            "UNKNOWN_IDENTIFIER": b"private-mock-identifier",
        }
        self.transport.values.update(private)
        with self.assertLogs("pyvuepro.rpc", level="DEBUG") as logs:
            await self.camera.identity()
            await self.camera.write_raw("DATETIME", private["DATETIME"])
            await self.camera.read_raw("DATETIME")
            await self.camera.write_raw("GPS_LOCATION", private["GPS_LOCATION"])
            await self.camera.read_raw("GPS_LOCATION")
            await self.camera.read_raw("UNKNOWN_IDENTIFIER")
        output = "\n".join(logs.output)
        self.assertIn("RPC R_SERIAL_NUMBER response=<redacted>", output)
        self.assertIn("RPC W_DATETIME request payload=<redacted>", output)
        self.assertIn("RPC R_DATETIME response=<redacted>", output)
        self.assertIn("RPC W_GPS_LOCATION request payload=<redacted>", output)
        self.assertIn("RPC R_UNKNOWN_IDENTIFIER response=<redacted>", output)
        for value in private.values():
            self.assertNotIn(value.decode("ascii"), output)
            self.assertNotIn(value.hex(" "), output)
            self.assertNotIn(value.hex(), output)

    async def test_normal_warning_level_emits_no_rpc_logs(self):
        logger = logging.Logger("isolated-pyvuepro", level=logging.WARNING)
        handler = logging.handlers.BufferingHandler(100)
        logger.addHandler(handler)
        with patch("pyvuepro.rpc._LOGGER", logger):
            await self.camera.set_contrast(64)
        self.assertEqual(handler.buffer, [])

    async def test_timeout_is_logged_and_still_invalidates_without_retry(self):
        self.transport.auto_respond = False
        self.camera.rpc.timeout = 0.01
        with self.assertLogs("pyvuepro.rpc", level="DEBUG") as logs:
            with self.assertRaises(RpcTimeout):
                await self.camera.get_roi()
        self.assertIn("RPC R_IR_ROI timeout elapsed=", "\n".join(logs.output))
        self.assertFalse(self.camera.rpc.is_valid)
        self.assertFalse(self.transport.is_connected)
        self.assertEqual(self.transport.writes, [(FUNCTION, b"R_IR_ROI", True)])

    async def test_transport_errors_log_class_without_backend_identifiers(self):
        async def fail(uuid, payload):
            raise OSError("private-mock-peer at private-mock-location")

        self.transport.on_write = fail
        with self.assertLogs("pyvuepro.rpc", level="DEBUG") as logs:
            with self.assertRaises(TransportError):
                await self.camera.get_roi()
        output = "\n".join(logs.output)
        self.assertIn("transport failure (OSError) elapsed=", output)
        self.assertNotIn("private-mock-peer", output)
        self.assertNotIn("private-mock-location", output)
        self.assertTrue(all(record.exc_info is None for record in logs.records))
        self.assertFalse(self.camera.rpc.is_valid)


class RpcTimeoutDefaultsTests(unittest.TestCase):
    def test_default_and_configured_timeouts_for_all_entry_points(self):
        for kwargs, expected in (({}, 15.0), ({"timeout": 2.5}, 2.5)):
            self.assertEqual(
                RpcSession(MockBluetoothTransport(), **kwargs).timeout, expected
            )
            self.assertEqual(
                VuePro(MockBluetoothTransport(), **kwargs).rpc.timeout, expected
            )
            with patch(
                "pyvuepro.camera.BleakTransport", return_value=MockBluetoothTransport()
            ):
                self.assertEqual(
                    VuePro.connect("mock-address", **kwargs).rpc.timeout, expected
                )
