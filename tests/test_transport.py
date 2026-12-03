import sys
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from pyvuepro import VuePro, scan
from pyvuepro.constants import FUNCTION, FUNCTION_RESULT, SERVICE
from pyvuepro.transport import BleakTransport


class BleakAdapterTests(unittest.IsolatedAsyncioTestCase):
    """Replace even the optional Bleak import, so these tests need no backend."""

    async def test_adapter_preserves_bytes_response_and_disconnect_callback(self):
        client = SimpleNamespace(
            is_connected=True,
            connect=AsyncMock(),
            disconnect=AsyncMock(),
            start_notify=AsyncMock(),
            stop_notify=AsyncMock(),
            write_gatt_char=AsyncMock(),
        )
        module = ModuleType("bleak")
        module.BleakClient = Mock(return_value=client)
        with patch.dict(sys.modules, bleak=module):
            transport = BleakTransport("mock-address", connect_timeout=12)
            callback = Mock()
            transport.set_disconnected_callback(callback)
            await transport.connect()
            self.assertTrue(transport.is_connected)
            received = []
            await transport.start_notify(FUNCTION_RESULT, received.append)
            notification = client.start_notify.call_args.args[1]
            notification(object(), bytearray(b"\xff\x00"))
            self.assertEqual(received, [b"\xff\x00"])
            self.assertIsInstance(received[0], bytes)
            await transport.write_gatt_char(FUNCTION, b"R_IR_ROI", response=True)
            client.write_gatt_char.assert_awaited_once_with(
                FUNCTION, b"R_IR_ROI", response=True
            )
            module.BleakClient.call_args.kwargs["disconnected_callback"](client)
            callback.assert_called_once_with()
            await transport.stop_notify(FUNCTION_RESULT)
            await transport.disconnect()
            client.disconnect.assert_awaited_once()

    async def test_connect_factory_does_not_open_connection(self):
        client = SimpleNamespace(connect=AsyncMock())
        module = ModuleType("bleak")
        module.BleakClient = Mock(return_value=client)
        with patch.dict(sys.modules, bleak=module):
            VuePro.connect("mock-address")
        client.connect.assert_not_awaited()

    async def test_scan_candidates_uses_service_or_name_without_connecting(self):
        def entry(address, device_name, local_name, services):
            return (
                SimpleNamespace(address=address, name=device_name),
                SimpleNamespace(local_name=local_name, service_uuids=services),
            )

        devices = {
            "a": entry("a", None, "other name", [SERVICE.upper()]),
            "b": entry("b", "VP-test", None, []),
            "c": entry("c", "unrelated", None, []),
        }
        module = ModuleType("bleak")
        module.BleakScanner = SimpleNamespace(discover=AsyncMock(return_value=devices))
        with patch.dict(sys.modules, bleak=module):
            found = await scan(timeout=2)
        module.BleakScanner.discover.assert_awaited_once_with(
            timeout=2, return_adv=True
        )
        self.assertEqual([item.address for item in found], ["a", "b"])
        self.assertEqual([item.service_advertised for item in found], [True, False])
