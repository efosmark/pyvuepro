import asyncio
import unittest

from pyvuepro import (
    ConnectionInvalidated,
    DecodeError,
    Evidence,
    Palette,
    ProtocolError,
    RpcTimeout,
    Scene,
    SessionState,
    TransportError,
    VerificationError,
    VuePro,
    WriteRejected,
)
from pyvuepro import (
    properties as p,
)
from pyvuepro.constants import (
    FUNCTION,
    FUNCTION_PARAM,
    FUNCTION_RESULT,
    UNKNOWN,
    VALUE_CHANGED,
)

from .fakes import MockBluetoothTransport


class CameraTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.transport = MockBluetoothTransport()
        self.camera = VuePro(
            self.transport, timeout=0.2, settle_delay=0, cleanup_timeout=0.1
        )
        await self.camera.__aenter__()

    async def asyncTearDown(self):
        await self.camera.close()

    def functions(self):
        return [
            payload for uuid, payload, _ in self.transport.writes if uuid == FUNCTION
        ]

    async def test_connect_only_subscribes_and_close_cleans_up(self):
        self.assertEqual(self.transport.subscriptions, [FUNCTION_RESULT, VALUE_CHANGED])
        self.assertEqual(self.transport.writes, [])
        await self.camera.close()
        self.assertEqual(self.transport.stopped, [VALUE_CHANGED, FUNCTION_RESULT])
        self.assertEqual(self.transport.disconnect_count, 1)
        self.assertEqual(self.camera.rpc.state, SessionState.CLOSED)
        await self.camera.close()
        self.assertEqual(self.transport.disconnect_count, 1)

    async def test_zero_read_is_a_value_and_ascii_looking_roi_is_numeric(self):
        self.assertFalse(await self.camera.read(p.LED_ENABLED))
        self.transport.values["IR_ROI"] = b"d"
        self.assertEqual(await self.camera.get_roi(), 100)
        self.assertTrue(all(response for _, _, response in self.transport.writes))

    async def test_verified_write_exact_bytes_and_order(self):
        result = await self.camera.set_brightness(8192)
        self.assertEqual(
            self.transport.writes,
            [
                (FUNCTION_PARAM, b"\x00\x20", True),
                (FUNCTION, b"W_TAU_BRIGHTNESS", True),
                (FUNCTION, b"R_TAU_BRIGHTNESS", True),
            ],
        )
        self.assertEqual(
            (result.ack, result.readback, result.raw_readback),
            (b"\x00", 8192, b"\x00\x20"),
        )
        self.assertTrue(result.verified)

    async def test_manual_brightness_and_contrast_are_independent(self):
        await self.camera.set_scene(Scene.MANUAL)
        await self.camera.set_brightness(8192)
        await self.camera.set_contrast(64)
        self.assertEqual(await self.camera.get_scene(), Scene.MANUAL)
        self.assertEqual(await self.camera.get_brightness(), 8192)
        self.assertEqual(await self.camera.get_contrast(), 64)
        self.assertNotIn(b"W_IR_ROI", self.functions())
        self.assertNotIn(b"W_IR_DO_FFC", self.functions())

    async def test_signed_controls_and_led(self):
        await self.camera.set_dde(-20)
        await self.camera.set_ace(-8)
        await self.camera.set_sso(100)
        await self.camera.set_led(True)
        parameters = [
            payload
            for uuid, payload, _ in self.transport.writes
            if uuid == FUNCTION_PARAM
        ]
        self.assertEqual(parameters, [b"\xec", b"\xf8", b"\x64", b"\x01"])

    async def test_hardware_verified_palettes_use_exact_names_and_readback(self):
        for palette, wire in (
            (Palette.WHITE_HOT, b"WhiteHot"),
            (Palette.BLACK_HOT, b"BlackHot"),
            (Palette.GREEN_HOT, b"GreenHot"),
            (Palette.FUSION, b"Fusion"),
            (Palette.IRONBOW, b"Ironbow"),
            (Palette.LAVA, b"Lava"),
            (Palette.ARCTIC, b"Arctic"),
            (Palette.GREY_RED, b"GreyRed"),
            (Palette.INST_ALERT, b"InstAlert"),
        ):
            with self.subTest(palette=palette):
                self.transport.writes.clear()
                result = await self.camera.set_palette(palette)
                self.assertEqual(
                    self.transport.writes,
                    [
                        (FUNCTION_PARAM, wire, True),
                        (FUNCTION, b"W_IR_COLOR_LUT", True),
                        (FUNCTION, b"R_IR_COLOR_LUT", True),
                    ],
                )
                self.assertEqual(result.ack, b"\x00")
                self.assertEqual(result.readback, palette)
                self.assertEqual(result.raw_readback, wire)
                self.assertTrue(result.verified)
                self.assertEqual(await self.camera.get_palette(), palette)
        self.assertIs(p.IR_COLOR_LUT.read_evidence, Evidence.VERIFIED)
        self.assertIs(p.IR_COLOR_LUT.write_evidence, Evidence.VERIFIED)

    async def test_target_rejects_raw_ironbow1_without_changing_palette(self):
        with self.assertRaises(WriteRejected) as ctx:
            await self.camera.write_raw(
                "IR_COLOR_LUT", b"Ironbow1", expected=b"Ironbow"
            )
        self.assertEqual(ctx.exception.response, b"\xff")
        self.assertEqual(self.functions(), [b"W_IR_COLOR_LUT"])
        self.assertEqual(self.transport.values["IR_COLOR_LUT"], b"WhiteHot")
        self.assertTrue(self.camera.rpc.is_valid)
        self.assertEqual(await self.camera.get_palette(), Palette.WHITE_HOT)
        self.assertTrue((await self.camera.set_palette(Palette.IRONBOW)).verified)

    async def test_arctic_applied_before_verification_timeout_requires_reconnect(self):
        self.camera.rpc.timeout = 0.01

        async def omit_readback(uuid, payload):
            if payload == b"R_IR_COLOR_LUT":
                self.transport.auto_respond = False

        self.transport.on_write = omit_readback
        with self.assertRaises(RpcTimeout):
            await self.camera.set_palette(Palette.ARCTIC)
        self.assertEqual(self.transport.values["IR_COLOR_LUT"], b"Arctic")
        self.assertEqual(self.functions(), [b"W_IR_COLOR_LUT", b"R_IR_COLOR_LUT"])
        self.assertEqual(self.camera.rpc.state, SessionState.INVALID)
        self.assertFalse(self.transport.is_connected)
        with self.assertRaises(ConnectionInvalidated):
            await self.camera.get_palette()
        fresh = MockBluetoothTransport()
        fresh.values["IR_COLOR_LUT"] = self.transport.values["IR_COLOR_LUT"]
        async with VuePro(fresh, settle_delay=0) as camera:
            self.assertIs(await camera.get_palette(), Palette.ARCTIC)
        self.assertEqual(fresh.writes, [(FUNCTION, b"R_IR_COLOR_LUT", True)])

    async def test_identity_is_explicit_and_read_only(self):
        result = await self.camera.identity()
        self.assertEqual(result.part_number, "test-part")
        self.assertEqual(result.firmware_upgrade_version, "")
        self.assertTrue(all(f.startswith(b"R_") for f in self.functions()))

    async def test_ack_does_not_hide_roi_mismatch(self):
        self.transport.coerce["IR_ROI"] = b"\x64"
        with self.assertRaises(VerificationError) as ctx:
            await self.camera.set_roi(50)
        self.assertEqual((ctx.exception.expected, ctx.exception.actual), (50, 100))
        self.assertEqual(ctx.exception.payload, b"\x64")
        self.assertTrue(self.camera.rpc.is_valid)
        self.assertEqual(await self.camera.get_roi(), 100)

    async def test_validation_has_no_wire_side_effects(self):
        for value in (0, 5, 42, 101):
            with self.assertRaises(ValueError):
                await self.camera.set_roi(value)
        with self.assertRaises(ValueError):
            await self.camera.write(p.PART_NUMBER, "not-writable")
        with self.assertRaises(TypeError):
            await self.camera.set_brightness(True)
        self.assertEqual(self.transport.writes, [])

    async def test_ack_must_be_exactly_one_zero_byte(self):
        for ack in (b"", b"\x01", b"\x00\x00", b"OK"):
            self.transport.ack = ack
            with self.assertRaises(WriteRejected) as ctx:
                await self.camera.set_roi(50)
            self.assertEqual(ctx.exception.response, ack)
            self.assertTrue(self.camera.rpc.is_valid)
        self.assertNotIn(b"R_IR_ROI", self.functions())

    async def test_verification_can_be_disabled_explicitly(self):
        result = await self.camera.set_contrast(64, verify=False)
        self.assertFalse(result.verified)
        self.assertIsNone(result.readback)
        self.assertEqual(self.functions(), [b"W_TAU_CONTRAST"])

    async def test_bad_decode_preserves_raw_and_does_not_poison_session(self):
        self.transport.values["TAU_BRIGHTNESS"] = b"\x20"
        with self.assertRaises(DecodeError) as ctx:
            await self.camera.get_brightness()
        self.assertEqual(ctx.exception.payload, b"\x20")
        self.assertTrue(self.camera.rpc.is_valid)
        self.assertEqual(await self.camera.read_raw("TAU_BRIGHTNESS"), b"\x20")

    async def test_raw_access_keeps_bytes_and_supports_explicit_verification(self):
        self.transport.values["NEW_PROPERTY"] = b"\xff\x00A"
        self.assertEqual(await self.camera.raw_rpc("R_NEW_PROPERTY"), b"\xff\x00A")
        self.transport.coerce["IR_ROI"] = b"\x64"
        with self.assertRaises(VerificationError):
            await self.camera.write_raw("IR_ROI", b"\x2a", expected=b"\x2a")
        result = await self.camera.write_raw("NEW_PROPERTY", b"", expected=b"")
        self.assertEqual(result.readback, b"")

    async def test_invalid_raw_names_and_mutable_parameters_do_not_send(self):
        for name in ("", "IR_ROI\x00", "ir_roi", "IR_ROI\n", "IR_é"):
            with self.assertRaises(ValueError):
                await self.camera.read_raw(name)
        with self.assertRaises(TypeError):
            await self.camera.raw_rpc("EXPERIMENT", bytearray(b"\x01"))
        self.assertEqual(self.transport.writes, [])

    async def test_concurrent_setters_and_reads_cannot_interleave_readback(self):
        async def yield_during_gatt(uuid, payload):
            await asyncio.sleep(0)

        self.transport.on_write = yield_during_gatt
        await asyncio.gather(
            self.camera.set_brightness(1234),
            self.camera.set_contrast(87),
            self.camera.get_roi(),
            self.camera.set_scene(Scene.MANUAL),
        )
        self.assertEqual(
            self.functions(),
            [
                b"W_TAU_BRIGHTNESS",
                b"R_TAU_BRIGHTNESS",
                b"W_TAU_CONTRAST",
                b"R_TAU_CONTRAST",
                b"R_IR_ROI",
                b"W_IR_SCENE",
                b"R_IR_SCENE",
            ],
        )

    async def test_change_events_remain_separate_from_pending_results(self):
        self.transport.auto_respond = False
        task = asyncio.create_task(self.camera.get_roi())
        await self.transport.function_started.wait()
        self.transport.emit(VALUE_CHANGED, b"TAU_CONTRAST")
        self.transport.emit(VALUE_CHANGED, b"\xff\x00")
        await asyncio.sleep(0)
        self.assertFalse(task.done())
        self.assertEqual(self.functions(), [b"R_IR_ROI"])
        event = self.camera.rpc.changes.get_nowait()
        self.assertEqual(
            (event.property_name, event.payload), ("TAU_CONTRAST", b"TAU_CONTRAST")
        )
        self.assertIsNone(self.camera.rpc.changes.get_nowait().property_name)
        self.transport.emit(FUNCTION_RESULT, b"\x19")
        self.assertEqual(await task, 25)

    async def test_timeout_invalidates_and_late_result_cannot_be_reused(self):
        self.camera.rpc.timeout = 0.01
        self.transport.auto_respond = False
        stale_callback = self.transport.callbacks[FUNCTION_RESULT]
        with self.assertRaises(RpcTimeout):
            await self.camera.get_roi()
        self.assertEqual(self.camera.rpc.state, SessionState.INVALID)
        self.assertFalse(self.transport.is_connected)
        stale_callback(b"\x64")
        count = len(self.transport.writes)
        with self.assertRaises(ConnectionInvalidated):
            await self.camera.get_roi()
        self.assertEqual(len(self.transport.writes), count)
        with self.assertRaises(ConnectionInvalidated):
            await self.camera.rpc.open()

    async def test_gatt_write_is_also_bounded_by_rpc_timeout(self):
        self.camera.rpc.timeout = 0.01

        async def hang(uuid, payload):
            await asyncio.Event().wait()

        self.transport.on_write = hang
        with self.assertRaises(RpcTimeout):
            await self.camera.set_brightness(8192)
        self.assertEqual(self.functions(), [])
        self.assertFalse(self.transport.is_connected)

    async def test_cancellation_after_send_invalidates(self):
        self.transport.auto_respond = False
        task = asyncio.create_task(self.camera.get_roi())
        await self.transport.function_started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.camera.rpc.state, SessionState.INVALID)
        self.assertFalse(self.transport.is_connected)

    async def test_cancellation_during_parameter_write_invalidates(self):
        started = asyncio.Event()

        async def block_parameter(uuid, payload):
            started.set()
            await asyncio.Event().wait()

        self.transport.on_write = block_parameter
        task = asyncio.create_task(self.camera.set_contrast(64))
        await started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.camera.rpc.state, SessionState.INVALID)
        self.assertFalse(self.transport.is_connected)

    async def test_cancellation_while_waiting_for_lock_does_not_invalidate(self):
        self.transport.auto_respond = False
        first = asyncio.create_task(self.camera.get_roi())
        await self.transport.function_started.wait()
        waiting = asyncio.create_task(self.camera.get_contrast())
        await asyncio.sleep(0)
        waiting.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiting
        self.assertTrue(self.camera.rpc.is_valid)
        self.transport.emit(FUNCTION_RESULT, b"\x32")
        self.assertEqual(await first, 50)
        self.assertEqual(self.functions(), [b"R_IR_ROI"])

    async def test_transport_failure_does_not_retry_write(self):
        async def fail(uuid, payload):
            if uuid == FUNCTION:
                raise OSError("Mock uncertain GATT failure")

        self.transport.on_write = fail
        with self.assertRaises(TransportError):
            await self.camera.set_contrast(64)
        self.assertEqual(self.functions(), [b"W_TAU_CONTRAST"])
        self.assertEqual(self.camera.rpc.state, SessionState.INVALID)

    async def test_unsolicited_and_duplicate_results_invalidate(self):
        self.transport.emit(FUNCTION_RESULT, b"\x01")
        self.assertEqual(self.camera.rpc.state, SessionState.INVALID)
        with self.assertRaises(ProtocolError):
            await self.camera.get_roi()
        self.assertEqual(self.camera.rpc.unexpected_results.get_nowait(), b"\x01")

    async def test_duplicate_result_before_att_completion_invalidates(self):
        async def duplicate(uuid, payload):
            if uuid == FUNCTION:
                self.transport.emit(FUNCTION_RESULT, b"\x32")
                self.transport.emit(FUNCTION_RESULT, b"\x64")

        self.transport.on_write = duplicate
        self.transport.auto_respond = False
        with self.assertRaises(ProtocolError):
            await self.camera.get_roi()
        self.assertFalse(self.transport.is_connected)

    async def test_result_during_parameter_write_is_not_an_ack(self):
        async def unsolicited(uuid, payload):
            if uuid == FUNCTION_PARAM:
                self.transport.emit(FUNCTION_RESULT, b"\x00")

        self.transport.on_write = unsolicited
        with self.assertRaises(ProtocolError):
            await self.camera.set_contrast(64)
        self.assertEqual(self.functions(), [])

    async def test_disconnect_wakes_waiter_and_blocks_queued_request(self):
        self.transport.auto_respond = False
        first = asyncio.create_task(self.camera.get_roi())
        await self.transport.function_started.wait()
        second = asyncio.create_task(self.camera.get_contrast())
        self.transport.drop_connection()
        for task in (first, second):
            with self.assertRaises(ConnectionInvalidated):
                await task
        self.assertEqual(self.functions(), [b"R_IR_ROI"])

    async def test_close_wakes_pending_request(self):
        self.transport.auto_respond = False
        task = asyncio.create_task(self.camera.get_roi())
        await self.transport.function_started.wait()
        await self.camera.close()
        with self.assertRaises(ConnectionInvalidated):
            await task
        self.assertEqual(self.camera.rpc.state, SessionState.CLOSED)

    async def test_stop_notify_failure_still_disconnects(self):
        self.transport.fail_stop = True
        await self.camera.close()
        self.assertFalse(self.transport.is_connected)
        self.assertEqual(len(self.camera.rpc.cleanup_errors), 2)

    async def test_verification_timeout_never_replays_acknowledged_write(self):
        self.camera.rpc.timeout = 0.01

        async def stop_after_ack(uuid, payload):
            if payload == b"R_TAU_CONTRAST":
                self.transport.auto_respond = False

        self.transport.on_write = stop_after_ack
        with self.assertRaises(RpcTimeout):
            await self.camera.set_contrast(64)
        self.assertEqual(self.functions(), [b"W_TAU_CONTRAST", b"R_TAU_CONTRAST"])
        self.assertEqual(self.transport.values["TAU_CONTRAST"], b"\x40")
        self.assertFalse(self.camera.rpc.is_valid)

    async def test_cleanup_timeout_still_attempts_disconnect(self):
        self.camera.rpc._cleanup_timeout = 0.01

        async def hung_stop(uuid):
            await asyncio.Event().wait()

        self.transport.stop_notify = hung_stop
        await self.camera.close()
        self.assertFalse(self.transport.is_connected)
        self.assertEqual(len(self.camera.rpc.cleanup_errors), 2)
        self.assertTrue(
            all(isinstance(e, TimeoutError) for e in self.camera.rpc.cleanup_errors)
        )

    async def test_close_waits_for_gatt_completion_before_disconnect(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def block_gatt(uuid, payload):
            started.set()
            await release.wait()

        self.transport.on_write = block_gatt
        request = asyncio.create_task(self.camera.get_roi())
        await started.wait()
        closing = asyncio.create_task(self.camera.close())
        await asyncio.sleep(0)
        self.assertEqual(self.transport.disconnect_count, 0)
        release.set()
        with self.assertRaises(ConnectionInvalidated):
            await request
        await closing
        self.assertFalse(self.transport.is_connected)


class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_subscription_disconnects(self):
        transport = MockBluetoothTransport()
        original = transport.start_notify

        async def fail_changed(uuid, callback):
            if uuid == VALUE_CHANGED:
                raise OSError("Mock subscription failure")
            await original(uuid, callback)

        transport.start_notify = fail_changed
        camera = VuePro(transport, settle_delay=0)
        with self.assertRaises(TransportError):
            await camera.__aenter__()
        self.assertFalse(transport.is_connected)
        self.assertEqual(transport.stopped, [FUNCTION_RESULT])

    async def test_close_during_connect_waits_then_disconnects(self):
        transport = MockBluetoothTransport()
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_connect():
            started.set()
            await release.wait()
            transport.is_connected = True

        transport.connect = slow_connect
        camera = VuePro(transport, settle_delay=0)
        opening = asyncio.create_task(camera.__aenter__())
        await started.wait()
        closing = asyncio.create_task(camera.close())
        await asyncio.sleep(0)
        self.assertFalse(closing.done())
        release.set()
        with self.assertRaises(ConnectionInvalidated):
            await opening
        await closing
        self.assertFalse(transport.is_connected)
        self.assertEqual(transport.disconnect_count, 1)
        self.assertEqual(camera.rpc.state, SessionState.CLOSED)

    async def test_cancellation_during_setup_disconnects(self):
        transport = MockBluetoothTransport()
        started = asyncio.Event()

        async def slow_connect():
            transport.is_connected = True
            started.set()
            await asyncio.Event().wait()

        transport.connect = slow_connect
        camera = VuePro(transport, settle_delay=0)
        opening = asyncio.create_task(camera.__aenter__())
        await started.wait()
        opening.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await opening
        self.assertFalse(transport.is_connected)
        self.assertEqual(camera.rpc.state, SessionState.INVALID)

    async def test_unknown_subscription_is_explicit(self):
        transport = MockBluetoothTransport()
        async with VuePro(transport, settle_delay=0, subscribe_unknown=True) as camera:
            transport.emit(UNKNOWN, b"diagnostic")
            self.assertEqual(camera.rpc.unknown.get_nowait(), b"diagnostic")
            self.assertEqual(transport.writes, [])

    async def test_reconnect_uses_new_session_and_never_replays_write(self):
        first_transport = MockBluetoothTransport()
        camera = VuePro(first_transport, timeout=0.01, settle_delay=0)
        async with camera:
            first_transport.auto_respond = False
            with self.assertRaises(RpcTimeout):
                await camera.set_contrast(64)
        second_transport = MockBluetoothTransport()
        async with VuePro(second_transport, settle_delay=0) as second:
            self.assertEqual(second_transport.writes, [])
            self.assertEqual(await second.get_contrast(), 32)

    def test_invalid_deadlines_rejected(self):
        for timeout in (0, -1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                VuePro(MockBluetoothTransport(), timeout=timeout)
