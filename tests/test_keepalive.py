"""Deterministic idle timing with real asyncio locks and mocked GATT I/O."""

import asyncio
import unittest
from unittest.mock import patch

from pyvuepro import (
    ConnectionInvalidated,
    IRVideoFormat,
    RebootPolicy,
    RpcSession,
    RpcTimeout,
    SessionState,
    TransportError,
    VuePro,
)
from pyvuepro.constants import FUNCTION, FUNCTION_RESULT

from .fakes import MockBluetoothTransport


class ControlledClock:
    """Replace only rpc.py's clock/sleep; asyncio deadlines still use real time."""

    def __init__(self):
        self.now = 100.0
        self.timers = []
        self.sleeps = asyncio.Queue()

    def __getattr__(self, name):
        return getattr(asyncio, name)

    def monotonic(self):
        return self.now

    async def sleep(self, delay):
        if delay <= 0:
            await asyncio.sleep(0)
            return
        future = asyncio.get_running_loop().create_future()
        timer = (self.now + delay, future)
        self.timers.append(timer)
        self.sleeps.put_nowait(delay)
        try:
            await future
        finally:
            self.timers.remove(timer)

    def advance(self, seconds):
        self.now += seconds
        for deadline, future in self.timers:
            if deadline <= self.now and not future.done():
                future.set_result(None)

    async def next_sleep(self):
        return await asyncio.wait_for(self.sleeps.get(), timeout=1)


class KeepaliveTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock = ControlledClock()
        self.enterContext(patch("pyvuepro.rpc.monotonic", self.clock.monotonic))
        self.enterContext(patch("pyvuepro.rpc.asyncio", self.clock))
        self.transport = MockBluetoothTransport()
        self.camera = VuePro(
            self.transport,
            settle_delay=0,
            timeout=0.1,
            cleanup_timeout=0.1,
            keepalive_interval=5,
        )
        await self.camera.__aenter__()
        self.assertEqual(await self.clock.next_sleep(), 5)

    async def asyncTearDown(self):
        await asyncio.wait_for(self.camera.close(), timeout=1)

    def functions(self):
        return [data for uuid, data, _ in self.transport.writes if uuid == FUNCTION]

    async def test_idle_heartbeats_only_read_datetime_after_full_interval(self):
        self.assertEqual(self.transport.writes, [])
        self.clock.advance(4)
        await asyncio.sleep(0)
        self.assertEqual(self.transport.writes, [])
        self.clock.advance(1)
        self.assertEqual(await self.clock.next_sleep(), 5)
        self.assertEqual(self.transport.writes, [(FUNCTION, b"R_DATETIME", True)])
        self.clock.advance(5)
        self.assertEqual(await self.clock.next_sleep(), 5)
        self.assertEqual(self.functions(), [b"R_DATETIME", b"R_DATETIME"])

    async def test_recent_successful_read_postpones_heartbeat(self):
        self.clock.advance(4)
        self.assertEqual(await self.camera.get_roi(), 10)
        self.clock.advance(1)
        self.assertEqual(await self.clock.next_sleep(), 4)
        self.assertEqual(self.functions(), [b"R_IR_ROI"])
        self.clock.advance(4)
        self.assertEqual(await self.clock.next_sleep(), 5)
        self.assertEqual(self.functions(), [b"R_IR_ROI", b"R_DATETIME"])

    async def test_unverified_write_and_raw_rpc_also_refresh_activity(self):
        self.clock.advance(4)
        await self.camera.set_contrast(64, verify=False)
        self.clock.advance(1)
        self.assertEqual(await self.clock.next_sleep(), 4)
        self.clock.advance(3)
        self.assertEqual(await self.camera.raw_rpc("R_IR_ROI"), b"\x0a")
        self.clock.advance(1)
        self.assertEqual(await self.clock.next_sleep(), 4)
        self.assertEqual(self.functions(), [b"W_TAU_CONTRAST", b"R_IR_ROI"])

    async def test_change_indications_do_not_count_as_rpc_activity(self):
        self.clock.advance(4)
        self.camera.rpc._on_change(b"IR_ROI")
        self.clock.advance(1)
        self.assertEqual(await self.clock.next_sleep(), 5)
        self.assertEqual(self.functions(), [b"R_DATETIME"])

    async def test_pending_user_rpc_blocks_heartbeat_and_its_success_suppresses_it(
        self,
    ):
        self.transport.auto_respond = False
        request = asyncio.create_task(self.camera.get_roi())
        await self.transport.function_started.wait()
        self.clock.advance(5)
        await asyncio.sleep(0)
        self.assertEqual(self.functions(), [b"R_IR_ROI"])
        self.transport.emit(FUNCTION_RESULT, b"\x19")
        self.assertEqual(await request, 25)
        self.assertEqual(await self.clock.next_sleep(), 5)
        self.assertEqual(self.functions(), [b"R_IR_ROI"])

    async def test_pending_heartbeat_serializes_foreground_rpc_and_keeps_results_separate(
        self,
    ):
        self.transport.auto_respond = False
        self.clock.advance(5)
        await self.transport.function_started.wait()
        request = asyncio.create_task(self.camera.get_roi())
        await asyncio.sleep(0)
        self.assertEqual(self.functions(), [b"R_DATETIME"])
        self.transport.auto_respond = True
        self.transport.emit(FUNCTION_RESULT, b"heartbeat reply")
        self.assertEqual(await asyncio.wait_for(request, timeout=1), 10)
        self.assertEqual(await self.clock.next_sleep(), 5)
        self.assertEqual(self.functions(), [b"R_DATETIME", b"R_IR_ROI"])

    async def test_heartbeat_rechecks_activity_after_waiting_for_transaction_lock(self):
        async with self.camera.rpc.transaction() as transaction:
            self.clock.advance(5)
            await asyncio.sleep(0)
            self.assertEqual(self.transport.writes, [])
            await transaction.read_raw("IR_ROI")
        self.assertEqual(await self.clock.next_sleep(), 5)
        self.assertEqual(self.functions(), [b"R_IR_ROI"])

    async def test_keepalive_cannot_split_parameter_ack_and_verification(self):
        async def become_idle_mid_write(uuid, payload):
            if payload == b"W_TAU_CONTRAST":
                self.clock.advance(5)
                await asyncio.sleep(0)

        self.transport.on_write = become_idle_mid_write
        result = await self.camera.set_contrast(64)
        self.assertTrue(result.verified)
        self.assertEqual(await self.clock.next_sleep(), 5)
        self.assertEqual(self.functions(), [b"W_TAU_CONTRAST", b"R_TAU_CONTRAST"])

    async def test_close_joins_sleeping_keepalive_and_prevents_future_traffic(self):
        task = self.camera.rpc._keepalive_task
        await self.camera.close()
        self.assertTrue(task.done())
        self.assertEqual(self.clock.timers, [])
        self.clock.advance(500)
        await asyncio.sleep(0)
        self.assertEqual(self.transport.writes, [])
        self.assertEqual(self.transport.disconnect_count, 1)

    async def test_close_cancels_keepalive_waiting_for_transaction_lock(self):
        async with self.camera.rpc.transaction():
            self.clock.advance(5)
            await asyncio.sleep(0)
            await asyncio.wait_for(self.camera.close(), timeout=1)
        self.assertTrue(self.camera.rpc._keepalive_task.done())
        self.assertEqual(self.transport.writes, [])

    async def test_close_during_keepalive_rpc_does_not_deadlock_cleanup(self):
        self.transport.auto_respond = False
        self.clock.advance(5)
        await self.transport.function_started.wait()
        await asyncio.wait_for(self.camera.close(), timeout=1)
        self.assertTrue(self.camera.rpc._keepalive_task.done())
        self.assertEqual(self.camera.rpc.state, SessionState.CLOSED)
        self.assertFalse(self.transport.is_connected)
        self.assertEqual(self.functions(), [b"R_DATETIME"])

    async def test_remote_disconnect_cancels_keepalive_and_cleans_up(self):
        self.transport.drop_connection()
        await self.camera.rpc._wait_cleanup()
        await asyncio.gather(self.camera.rpc._keepalive_task, return_exceptions=True)
        self.assertTrue(self.camera.rpc._keepalive_task.done())
        self.assertEqual(self.camera.rpc.state, SessionState.INVALID)
        self.clock.advance(500)
        self.assertEqual(self.transport.writes, [])

    async def test_timeout_from_keepalive_itself_invalidates_without_self_join(self):
        self.transport.auto_respond = False
        self.camera.rpc.timeout = 0.01
        self.clock.advance(5)
        await asyncio.wait_for(self.camera.rpc._keepalive_task, timeout=1)
        self.assertIsInstance(self.camera.rpc.invalid_reason, RpcTimeout)
        self.assertEqual(self.camera.rpc.state, SessionState.INVALID)
        self.assertFalse(self.transport.is_connected)
        self.assertEqual(self.functions(), [b"R_DATETIME"])
        with self.assertRaises(RpcTimeout):
            await self.camera.get_roi()
        self.assertEqual(self.functions(), [b"R_DATETIME"])

    async def test_keepalive_transport_failure_is_retained_without_retry(self):
        async def fail(uuid, payload):
            raise OSError("Mock GATT failure")

        self.transport.on_write = fail
        self.clock.advance(5)
        await asyncio.wait_for(self.camera.rpc._keepalive_task, timeout=1)
        self.assertIsInstance(self.camera.rpc.invalid_reason, TransportError)
        self.assertIsInstance(self.camera.rpc.invalid_reason.__cause__, OSError)
        self.assertFalse(self.transport.is_connected)
        self.assertEqual(self.functions(), [b"R_DATETIME"])

    async def test_cancelling_inflight_keepalive_invalidates_connection(self):
        self.transport.auto_respond = False
        self.clock.advance(5)
        await self.transport.function_started.wait()
        task = self.camera.rpc._keepalive_task
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=1)
        self.assertEqual(self.camera.rpc.state, SessionState.INVALID)
        self.assertFalse(self.transport.is_connected)

    async def test_configuration_retirement_stops_keepalive(self):
        result = await self.camera.set_ir_video_format(
            IRVideoFormat.H264, reboot_policy=RebootPolicy.RECONNECT_AFTER_ACK
        )
        self.assertTrue(result.reconnect_required)
        await asyncio.gather(self.camera.rpc._keepalive_task, return_exceptions=True)
        self.clock.advance(500)
        self.assertEqual(
            self.functions(), [b"R_RECORD_STATUS", b"W_IR_VIDEO_FILE_TYPE"]
        )
        self.assertTrue(self.camera.rpc._keepalive_task.done())

    async def test_cancelling_close_does_not_abandon_inflight_keepalive_cleanup(self):
        self.transport.auto_respond = False
        self.clock.advance(5)
        await self.transport.function_started.wait()
        disconnecting = asyncio.Event()
        release = asyncio.Event()
        original_disconnect = self.transport.disconnect

        async def delayed_disconnect():
            disconnecting.set()
            await release.wait()
            await original_disconnect()

        self.transport.disconnect = delayed_disconnect
        closing = asyncio.create_task(self.camera.close())
        await disconnecting.wait()
        closing.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await closing
        release.set()
        await self.camera.rpc._wait_cleanup()
        await asyncio.gather(self.camera.rpc._keepalive_task, return_exceptions=True)
        self.assertTrue(self.camera.rpc._keepalive_task.done())
        self.assertFalse(self.transport.is_connected)


class KeepaliveSetupTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_none_has_no_keepalive_task(self):
        transport = MockBluetoothTransport()
        async with VuePro(transport, settle_delay=0) as camera:
            self.assertIsNone(camera.rpc.keepalive_interval)
            self.assertIsNone(camera.rpc._keepalive_task)
            await camera.get_roi()
        self.assertEqual(transport.writes, [(FUNCTION, b"R_IR_ROI", True)])

    async def test_starts_only_after_subscriptions_and_settling(self):
        clock = ControlledClock()
        with (
            patch("pyvuepro.rpc.monotonic", clock.monotonic),
            patch("pyvuepro.rpc.asyncio", clock),
        ):
            transport = MockBluetoothTransport()
            camera = VuePro(transport, settle_delay=2, keepalive_interval=5)
            self.assertIsNone(camera.rpc._keepalive_task)
            opening = asyncio.create_task(camera.__aenter__())
            self.assertEqual(await clock.next_sleep(), 2)
            self.assertIsNone(camera.rpc._keepalive_task)
            self.assertEqual(transport.writes, [])
            clock.advance(2)
            await opening
            self.assertEqual(await clock.next_sleep(), 5)
            self.assertEqual(transport.writes, [])
            await camera.close()

    async def test_failed_setup_never_starts_keepalive(self):
        transport = MockBluetoothTransport()

        async def fail_subscription(uuid, callback):
            raise OSError("Mock subscription failure")

        transport.start_notify = fail_subscription
        camera = VuePro(transport, settle_delay=0, keepalive_interval=5)
        with self.assertRaises(ConnectionInvalidated):
            await camera.__aenter__()
        self.assertIsNone(camera.rpc._keepalive_task)
        self.assertFalse(transport.is_connected)

    def test_interval_validation_and_connect_factory_forwarding(self):
        for value in (0, -1, float("nan"), float("inf"), True, False):
            with self.subTest(value=value), self.assertRaises(ValueError):
                RpcSession(MockBluetoothTransport(), keepalive_interval=value)
        with patch(
            "pyvuepro.camera.BleakTransport", return_value=MockBluetoothTransport()
        ):
            camera = VuePro.connect("mock-address", keepalive_interval=5)
            self.assertEqual(camera.rpc.keepalive_interval, 5)
            self.assertIsNone(camera.rpc._keepalive_task)
            self.assertIsNone(VuePro.connect("mock-address").rpc.keepalive_interval)
