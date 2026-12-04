"""Source-derived operations tested entirely against an in-memory GATT peer."""

import asyncio
import unittest

from pyvuepro import (
    AnalogVideoFormat,
    CaptureMode,
    ConnectionInvalidated,
    DecodeError,
    Evidence,
    IRVideoFormat,
    PhotoFormat,
    RebootPolicy,
    ReconnectRequired,
    RecordingInProgress,
    RecordingMode,
    RecordingStatus,
    RpcTimeout,
    Scene,
    SessionState,
    VerificationError,
    VuePro,
    WriteRejected,
)
from pyvuepro import properties as p
from pyvuepro.constants import FUNCTION, FUNCTION_PARAM, FUNCTION_RESULT

from .fakes import MockBluetoothTransport


class CaptureControlTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.transport = MockBluetoothTransport()
        self.camera = VuePro(self.transport, timeout=0.1, settle_delay=0)
        await self.camera.__aenter__()

    async def asyncTearDown(self):
        await self.camera.close()

    def functions(self):
        return [data for uuid, data, _ in self.transport.writes if uuid == FUNCTION]

    async def test_existing_writable_properties_have_symmetric_helpers(self):
        for name, value, wire in (
            ("dde", -20, b"\xec"),
            ("ace", -8, b"\xf8"),
            ("sso", 100, b"\x64"),
            ("led", True, b"\x01"),
            ("zoom", 400, b"\x90\x01"),
            ("flip_horizontally", True, b"\x01"),
            ("flip_vertically", True, b"\x01"),
        ):
            with self.subTest(name=name):
                self.transport.writes.clear()
                result = await getattr(self.camera, f"set_{name}")(value)
                self.assertTrue(result.verified)
                self.assertEqual(await getattr(self.camera, f"get_{name}")(), value)
                self.assertEqual(self.transport.writes[0], (FUNCTION_PARAM, wire, True))
        self.assertEqual(await self.camera.get_gain(), 2)

    async def test_analog_and_photo_formats_use_literal_ascii(self):
        for name, values, property_name, guard in (
            ("analog_video_format", AnalogVideoFormat, "ANALOG_VIDEO_TYPE", []),
            ("photo_format", PhotoFormat, "STILL_FILE_TYPE", [b"R_RECORD_STATUS"]),
        ):
            for value in values:
                with self.subTest(name=name, value=value):
                    self.transport.writes.clear()
                    result = await getattr(self.camera, f"set_{name}")(value)
                    self.assertTrue(result.verified)
                    self.assertEqual(
                        self.functions(),
                        guard
                        + [
                            f"W_{property_name}".encode(),
                            f"R_{property_name}".encode(),
                        ],
                    )
                    parameters = [
                        data
                        for uuid, data, _ in self.transport.writes
                        if uuid == FUNCTION_PARAM
                    ]
                    self.assertEqual(parameters, [value.value.encode("ascii")])
                    self.assertEqual(await getattr(self.camera, f"get_{name}")(), value)
        self.assertNotIn(b"W_IR_DO_FFC", self.functions())

    async def test_ir_video_formats_use_vue_pro_choices_and_strict_readback(self):
        for value in IRVideoFormat:
            self.transport.writes.clear()
            result = await self.camera.set_ir_video_format(value)
            self.assertTrue(result.verified)
            self.assertFalse(result.reconnect_required)
            self.assertEqual(
                self.functions(),
                [
                    b"R_RECORD_STATUS",
                    b"W_IR_VIDEO_FILE_TYPE",
                    b"R_IR_VIDEO_FILE_TYPE",
                ],
            )
            self.assertEqual(
                self.transport.writes[1], (FUNCTION_PARAM, value.value.encode(), True)
            )
            self.assertEqual(await self.camera.get_ir_video_format(), value)

    async def test_unknown_shared_formats_and_wrong_enum_types_are_rejected(self):
        for prop, wire in (
            (p.IR_VIDEO_FILE_TYPE, b"CSQ"),
            (p.IR_VIDEO_FILE_TYPE, b"SEQ"),
            (p.STILL_FILE_TYPE, b"JPEG_AND_TIFF"),
            (p.RECORD_MODE, b"DISTANCE_STILL"),
        ):
            with self.assertRaises(DecodeError) as ctx:
                prop.codec.decode(wire)
            self.assertEqual(ctx.exception.payload, wire)
        with self.assertRaises(TypeError):
            await self.camera.set_photo_format(IRVideoFormat.TIFF)
        with self.assertRaises(TypeError):
            await self.camera.set_ir_video_format("TIFF")
        with self.assertRaises(TypeError):
            await self.camera.set_recording_mode(
                RecordingMode.TIMELAPSE, reboot_policy="verify"
            )
        self.assertEqual(self.transport.writes, [])

    async def test_ffc_and_custom_scene_slots_have_no_readback_or_scene_side_effect(
        self,
    ):
        ffc = await self.camera.perform_ffc()
        one = await self.camera.save_custom_scene(1)
        two = await self.camera.save_custom_scene(2)
        self.assertEqual(
            self.transport.writes,
            [
                (FUNCTION_PARAM, b"\x01", True),
                (FUNCTION, b"W_IR_DO_FFC", True),
                (FUNCTION_PARAM, b"\x01", True),
                (FUNCTION, b"W_SAVE_CUSTOM_SCENE", True),
                (FUNCTION_PARAM, b"\x02", True),
                (FUNCTION, b"W_SAVE_CUSTOM_SCENE", True),
            ],
        )
        for result in (ffc, one, two):
            self.assertEqual(result.ack, b"\x00")
        self.assertIs(ffc.evidence, Evidence.VERIFIED)
        for result in (one, two):
            self.assertIs(result.evidence, Evidence.SOURCE)
        self.assertEqual(self.transport.values["IR_SCENE"], b"Linear")

    async def test_custom_slot_validation_has_no_wire_side_effect(self):
        for slot in (0, 3, -1, True, "1", Scene.CUSTOM1):
            with self.subTest(slot=slot), self.assertRaises((TypeError, ValueError)):
                await self.camera.save_custom_scene(slot)
        self.assertEqual(self.transport.writes, [])

    async def test_rejected_action_is_not_retried_or_read(self):
        self.transport.ack = b"\x01"
        with self.assertRaises(WriteRejected):
            await self.camera.perform_ffc()
        self.assertEqual(self.functions(), [b"W_IR_DO_FFC"])
        self.assertTrue(self.camera.rpc.is_valid)

    async def test_action_timeout_invalidates_without_replay(self):
        self.camera.rpc.timeout = 0.01
        self.transport.auto_respond = False
        with self.assertRaises(RpcTimeout):
            await self.camera.save_custom_scene(1)
        self.assertEqual(self.functions(), [b"W_SAVE_CUSTOM_SCENE"])
        self.assertFalse(self.camera.rpc.is_valid)

    async def test_recording_uses_explicit_binary_status_commands(self):
        self.assertIs(await self.camera.get_recording_status(), RecordingStatus.STOPPED)
        started = await self.camera.start_recording()
        self.assertIs(started.readback, RecordingStatus.STARTED)
        stopped = await self.camera.stop_recording()
        self.assertIs(stopped.readback, RecordingStatus.STOPPED)
        self.assertEqual(
            [data for uuid, data, _ in self.transport.writes if uuid == FUNCTION_PARAM],
            [b"\x01", b"\x00"],
        )
        with self.assertRaises(TypeError):
            await self.camera.set_recording_status(True)
        for payload in (b"", b"\x02", b"\x00\x01", b"0"):
            with self.assertRaises(DecodeError):
                p.RECORD_STATUS.codec.decode(payload)

    async def test_transient_single_capture_status_reports_mismatch_without_retry(self):
        self.transport.values["STILL_PERIOD"] = b"\x00"
        self.transport.coerce["RECORD_STATUS"] = b"\x00"
        with self.assertRaises(VerificationError) as ctx:
            await self.camera.start_recording()
        self.assertIs(ctx.exception.actual, RecordingStatus.STOPPED)
        self.assertEqual(self.functions(), [b"W_RECORD_STATUS", b"R_RECORD_STATUS"])
        self.transport.writes.clear()
        result = await self.camera.start_recording(verify=False)
        self.assertFalse(result.verified)
        self.assertFalse(result.reconnect_required)
        self.assertEqual(self.functions(), [b"W_RECORD_STATUS"])
        self.assertTrue(self.camera.rpc.is_valid)

    async def test_capture_configuration_requires_stopped_without_auto_stopping(self):
        self.transport.values["RECORD_STATUS"] = b"\x01"
        operations = [
            lambda: self.camera.set_photo_format(PhotoFormat.FFF),
            lambda: self.camera.set_ir_video_format(IRVideoFormat.H264),
            lambda: self.camera.set_recording_mode(RecordingMode.TIMELAPSE),
            lambda: self.camera.set_still_period(0),
            lambda: self.camera.set_timelapse_period(2),
            lambda: self.camera.set_playback_framerate(60),
            lambda: self.camera.set_capture_mode(CaptureMode.VIDEO),
            lambda: self.camera.write(
                p.RECORD_MODE, RecordingMode.TIMELAPSE, verify=False
            ),
        ]
        for operation in operations:
            self.transport.writes.clear()
            with self.assertRaises(RecordingInProgress):
                await operation()
            self.assertEqual(self.functions(), [b"R_RECORD_STATUS"])
        self.assertTrue(self.camera.rpc.is_valid)

    async def test_periods_and_framerate_bounds_and_exact_unsigned_bytes(self):
        for name, values in (
            ("still_period", (0, 1, 60)),
            ("timelapse_period", (1, 60)),
            ("playback_framerate", (1, 60)),
        ):
            for value in values:
                self.transport.writes.clear()
                result = await getattr(self.camera, f"set_{name}")(value)
                self.assertEqual(result.readback, value)
                self.assertEqual(await getattr(self.camera, f"get_{name}")(), value)
                self.assertEqual(
                    self.transport.writes[1], (FUNCTION_PARAM, bytes([value]), True)
                )
            for value in (-1, 61, True, 1.5):
                self.transport.writes.clear()
                with self.assertRaises((ValueError, TypeError)):
                    await getattr(self.camera, f"set_{name}")(value)
                self.assertEqual(self.transport.writes, [])
        with self.assertRaises(ValueError):
            await self.camera.set_timelapse_period(0)
        with self.assertRaises(ValueError):
            await self.camera.set_playback_framerate(0)

    async def test_tones_are_independent_binary_flags_even_while_recording(self):
        self.transport.values["RECORD_STATUS"] = b"\x01"
        await self.camera.set_recording_tone(True)
        self.assertTrue(await self.camera.get_recording_tone())
        self.assertFalse(await self.camera.get_snapshot_tone())
        await self.camera.set_snapshot_tone(True)
        await self.camera.set_recording_tone(False)
        self.assertTrue(await self.camera.get_snapshot_tone())
        self.assertFalse(await self.camera.get_recording_tone())
        self.assertNotIn(b"W_RECORD_STATUS", self.functions())

    async def test_sd_card_capacity_preserves_u64_and_source_derived_units(self):
        capacity = 2**64 - 1
        self.transport.values["FREE_SD1_SPACE"] = (
            capacity.to_bytes(8, "little") + b"extra"
        )
        self.assertTrue(await self.camera.get_sd_card_present())
        self.assertEqual(await self.camera.get_available_capacity(), capacity)
        status = await self.camera.get_sd_card_status()
        self.assertTrue(status.present)
        self.assertEqual(status.available_bytes, capacity)
        self.transport.values["FREE_SD1_SPACE"] = bytes(8)
        self.assertEqual((await self.camera.get_sd_card_status()).available_bytes, 0)
        self.transport.values["FREE_SD1_SPACE"] = bytes(7)
        with self.assertRaises(DecodeError):
            await self.camera.get_available_capacity()

    async def test_absent_sd_card_does_not_query_stale_capacity(self):
        self.transport.values["SD1_CARD_PRESENT"] = b"\x00"
        self.transport.values["FREE_SD1_SPACE"] = b"bad"
        status = await self.camera.get_sd_card_status()
        self.assertFalse(status.present)
        self.assertIsNone(status.available_bytes)
        self.assertEqual(self.functions(), [b"R_SD1_CARD_PRESENT"])

    async def test_capture_mode_is_derived_from_recording_mode_and_period(self):
        for period, expected in (
            (0, CaptureMode.SINGLE),
            (1, CaptureMode.MULTIPLE),
            (60, CaptureMode.MULTIPLE),
        ):
            self.transport.values["STILL_PERIOD"] = bytes([period])
            self.assertIs(await self.camera.get_capture_mode(), expected)
        for mode, expected in (
            (RecordingMode.TIMELAPSE, CaptureMode.TIMELAPSE),
            (RecordingMode.REALTIME_VIDEO, CaptureMode.VIDEO),
        ):
            self.transport.values["RECORD_MODE"] = mode.value.encode()
            self.transport.writes.clear()
            self.assertIs(await self.camera.get_capture_mode(), expected)
            self.assertEqual(self.functions(), [b"R_RECORD_MODE"])
        self.transport.values["RECORD_MODE"] = b"DISTANCE_STILL"
        with self.assertRaises(DecodeError):
            await self.camera.get_capture_mode()

    async def test_single_multiple_switch_only_changes_period_if_already_periodic(self):
        for mode, kwargs, period in (
            (CaptureMode.SINGLE, {}, 0),
            (CaptureMode.MULTIPLE, {}, 1),
            (CaptureMode.MULTIPLE, {"still_period": 60}, 60),
        ):
            self.transport.writes.clear()
            result = await self.camera.set_capture_mode(mode, **kwargs)
            self.assertTrue(result.verified)
            self.assertFalse(result.reconnect_required)
            self.assertEqual(
                self.functions(),
                [
                    b"R_RECORD_STATUS",
                    b"R_RECORD_MODE",
                    b"W_STILL_PERIOD",
                    b"R_STILL_PERIOD",
                ],
            )
            self.assertEqual(self.transport.values["STILL_PERIOD"], bytes([period]))
            self.assertEqual(len(result.writes), 1)

    async def test_capture_parameters_validate_before_any_rpc(self):
        for mode, kwargs in (
            ("Single", {}),
            (CaptureMode.SINGLE, {"still_period": 0}),
            (CaptureMode.VIDEO, {"still_period": 1}),
            (CaptureMode.MULTIPLE, {"still_period": 0}),
            (CaptureMode.MULTIPLE, {"still_period": 61}),
            (CaptureMode.MULTIPLE, {"still_period": True}),
        ):
            with (
                self.subTest(mode=mode, kwargs=kwargs),
                self.assertRaises((ValueError, TypeError)),
            ):
                await self.camera.set_capture_mode(mode, **kwargs)
        self.assertEqual(self.transport.writes, [])

    async def test_capture_period_is_verified_before_rebooting_mode_write(self):
        self.transport.values["RECORD_MODE"] = b"REALTIME_VIDEO"
        result = await self.camera.set_capture_mode(CaptureMode.SINGLE)
        self.assertTrue(result.verified)
        self.assertEqual(
            self.functions(),
            [
                b"R_RECORD_STATUS",
                b"R_RECORD_MODE",
                b"W_STILL_PERIOD",
                b"R_STILL_PERIOD",
                b"W_RECORD_MODE",
                b"R_RECORD_MODE",
            ],
        )
        self.assertNotIn(b"W_RECORD_STATUS", self.functions())

    async def test_capture_period_mismatch_aborts_before_mode_write(self):
        self.transport.values["RECORD_MODE"] = b"REALTIME_VIDEO"
        self.transport.coerce["STILL_PERIOD"] = b"\x01"
        with self.assertRaises(VerificationError):
            await self.camera.set_capture_mode(CaptureMode.SINGLE)
        self.assertNotIn(b"W_RECORD_MODE", self.functions())
        self.assertTrue(self.camera.rpc.is_valid)

    async def test_capture_and_record_start_are_serialized_as_whole_operations(self):
        async def yield_gatt(uuid, payload):
            await asyncio.sleep(0)

        self.transport.on_write = yield_gatt
        await asyncio.gather(
            self.camera.set_capture_mode(CaptureMode.TIMELAPSE),
            self.camera.start_recording(),
        )
        self.assertEqual(
            self.functions(),
            [
                b"R_RECORD_STATUS",
                b"R_RECORD_MODE",
                b"W_RECORD_MODE",
                b"R_RECORD_MODE",
                b"W_RECORD_STATUS",
                b"R_RECORD_STATUS",
            ],
        )

    async def test_ack_then_disconnect_policy_retires_session_without_readback(self):
        result = await self.camera.set_recording_mode(
            RecordingMode.TIMELAPSE, reboot_policy=RebootPolicy.RECONNECT_AFTER_ACK
        )
        self.assertEqual(result.ack, b"\x00")
        self.assertFalse(result.verified)
        self.assertTrue(result.reconnect_required)
        self.assertEqual(self.camera.rpc.state, SessionState.INVALID)
        self.assertFalse(self.transport.is_connected)
        self.assertEqual(self.functions(), [b"R_RECORD_STATUS", b"W_RECORD_MODE"])
        count = len(self.transport.writes)
        with self.assertRaises(ReconnectRequired):
            await self.camera.get_roi()
        self.assertEqual(count, len(self.transport.writes))
        fresh = MockBluetoothTransport()
        fresh.values["RECORD_MODE"] = self.transport.values["RECORD_MODE"]
        async with VuePro(fresh, settle_delay=0) as camera:
            self.assertEqual(fresh.writes, [])
            self.assertIs(await camera.get_capture_mode(), CaptureMode.TIMELAPSE)

    async def test_generic_unverified_rebooting_write_also_retires_session(self):
        result = await self.camera.write(
            p.IR_VIDEO_FILE_TYPE, IRVideoFormat.H264, verify=False
        )
        self.assertTrue(result.reconnect_required)
        self.assertEqual(
            self.functions(), [b"R_RECORD_STATUS", b"W_IR_VIDEO_FILE_TYPE"]
        )
        self.assertFalse(self.camera.rpc.is_valid)

    async def test_retirement_blocks_a_concurrent_queued_rpc(self):
        async def yield_gatt(uuid, payload):
            await asyncio.sleep(0)

        self.transport.on_write = yield_gatt
        result, blocked = await asyncio.gather(
            self.camera.set_ir_video_format(
                IRVideoFormat.TIFF, reboot_policy=RebootPolicy.RECONNECT_AFTER_ACK
            ),
            self.camera.get_roi(),
            return_exceptions=True,
        )
        self.assertTrue(result.reconnect_required)
        self.assertIsInstance(blocked, ReconnectRequired)
        self.assertEqual(
            self.functions(), [b"R_RECORD_STATUS", b"W_IR_VIDEO_FILE_TYPE"]
        )

    async def test_unchanged_capture_mode_does_not_reboot_or_reset_other_periods(self):
        self.transport.values["RECORD_MODE"] = b"TIMELAPSE"
        original = {
            key: self.transport.values[key]
            for key in ("STILL_PERIOD", "TIMELAPSE_PERIOD", "PLAYBACK_FRAMERATE")
        }
        result = await self.camera.set_capture_mode(
            CaptureMode.TIMELAPSE, reboot_policy=RebootPolicy.RECONNECT_AFTER_ACK
        )
        self.assertEqual(result.writes, ())
        self.assertTrue(result.verified)
        self.assertFalse(result.reconnect_required)
        self.assertEqual(self.functions(), [b"R_RECORD_STATUS", b"R_RECORD_MODE"])
        self.assertTrue(self.camera.rpc.is_valid)
        for key, value in original.items():
            self.assertEqual(self.transport.values[key], value)

    async def test_composite_capture_reconnect_policy_finishes_period_before_retirement(
        self,
    ):
        self.transport.values["RECORD_MODE"] = b"REALTIME_VIDEO"
        result = await self.camera.set_capture_mode(
            CaptureMode.MULTIPLE,
            still_period=5,
            reboot_policy=RebootPolicy.RECONNECT_AFTER_ACK,
        )
        self.assertFalse(result.verified)
        self.assertTrue(result.reconnect_required)
        self.assertTrue(result.writes[0].verified)
        self.assertEqual(
            self.functions(),
            [
                b"R_RECORD_STATUS",
                b"R_RECORD_MODE",
                b"W_STILL_PERIOD",
                b"R_STILL_PERIOD",
                b"W_RECORD_MODE",
            ],
        )

    async def test_reboot_before_ack_remains_an_error_for_reconnect_policy(self):
        async def disconnect_on_write(uuid, payload):
            if payload == b"W_IR_VIDEO_FILE_TYPE":
                self.transport.auto_respond = False
                self.transport.drop_connection()

        self.transport.on_write = disconnect_on_write
        with self.assertRaises(ConnectionInvalidated):
            await self.camera.set_ir_video_format(
                IRVideoFormat.TIFF, reboot_policy=RebootPolicy.RECONNECT_AFTER_ACK
            )
        self.assertEqual(
            self.functions(), [b"R_RECORD_STATUS", b"W_IR_VIDEO_FILE_TYPE"]
        )
        self.assertFalse(self.camera.rpc.is_valid)

    async def test_ack_then_disconnect_during_att_completion_is_still_ambiguous(self):
        async def ack_then_drop(uuid, payload):
            if payload == b"W_RECORD_MODE":
                self.transport.auto_respond = False
                self.transport.emit(FUNCTION_RESULT, b"\x00")
                self.transport.drop_connection()

        self.transport.on_write = ack_then_drop
        with self.assertRaises(ConnectionInvalidated):
            await self.camera.set_recording_mode(
                RecordingMode.TIMELAPSE, reboot_policy=RebootPolicy.RECONNECT_AFTER_ACK
            )
        self.assertFalse(self.camera.rpc.is_valid)

    async def test_rebooting_verification_timeout_is_not_success_and_is_not_retried(
        self,
    ):
        self.camera.rpc.timeout = 0.01

        async def drop_readback(uuid, payload):
            if payload == b"R_IR_VIDEO_FILE_TYPE":
                self.transport.auto_respond = False

        self.transport.on_write = drop_readback
        with self.assertRaises(RpcTimeout):
            await self.camera.set_ir_video_format(IRVideoFormat.H264)
        self.assertEqual(
            self.functions(),
            [
                b"R_RECORD_STATUS",
                b"W_IR_VIDEO_FILE_TYPE",
                b"R_IR_VIDEO_FILE_TYPE",
            ],
        )
        self.assertFalse(self.camera.rpc.is_valid)

    async def test_negative_ack_does_not_retire_session_or_trigger_readback(self):
        self.transport.ack = b"\x01"
        with self.assertRaises(WriteRejected):
            await self.camera.set_recording_mode(
                RecordingMode.TIMELAPSE, reboot_policy=RebootPolicy.RECONNECT_AFTER_ACK
            )
        self.assertTrue(self.camera.rpc.is_valid)
        self.assertEqual(self.functions(), [b"R_RECORD_STATUS", b"W_RECORD_MODE"])

    async def test_transaction_handle_rejects_cross_task_nested_and_expired_use(self):
        async with self.camera.rpc.transaction() as transaction:
            task = asyncio.create_task(transaction.read_raw("IR_ROI"))
            with self.assertRaises(RuntimeError):
                await task
            with self.assertRaises(RuntimeError):
                await self.camera.get_roi()
            self.assertEqual(await transaction.read_raw("IR_ROI"), b"\x0a")
        with self.assertRaises(RuntimeError):
            await transaction.read_raw("IR_ROI")
        self.assertEqual(await self.camera.get_roi(), 10)

    def test_property_and_action_evidence_respects_hardware_validation(self):
        for prop in (
            p.ANALOG_VIDEO_TYPE,
            p.STILL_FILE_TYPE,
            p.IR_VIDEO_FILE_TYPE,
            p.RECORD_MODE,
            p.RECORD_STATUS,
            p.STILL_PERIOD,
            p.TIMELAPSE_PERIOD,
            p.PLAYBACK_FRAMERATE,
            p.RECORD_STATE_TONE,
            p.SNAPSHOT_TONE,
            p.SD1_CARD_PRESENT,
            p.FREE_SD1_SPACE,
        ):
            self.assertIs(prop.read_evidence, Evidence.SOURCE)
            if prop.writable:
                self.assertIs(prop.write_evidence, Evidence.SOURCE)
        self.assertIs(p.IR_DO_FFC.evidence, Evidence.VERIFIED)
        self.assertIs(p.SAVE_CUSTOM_SCENE.evidence, Evidence.SOURCE)
        self.assertFalse(p.IR_GAIN.writable)
