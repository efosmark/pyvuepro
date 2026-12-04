"""Standalone scene-lock RPCs; FFC timing observations are not simulated."""

import unittest

from pyvuepro import (
    DecodeError,
    Evidence,
    RpcTimeout,
    Scene,
    SessionState,
    VerificationError,
    VuePro,
    WriteRejected,
)
from pyvuepro import properties as p
from pyvuepro.codecs import BooleanCodec
from pyvuepro.constants import FUNCTION, FUNCTION_PARAM

from .fakes import MockBluetoothTransport


class SceneLockTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.transport = MockBluetoothTransport()
        self.camera = VuePro(self.transport, settle_delay=0, timeout=0.1)
        await self.camera.__aenter__()

    async def asyncTearDown(self):
        await self.camera.close()

    async def test_connection_does_not_write_scene_lock(self):
        self.assertEqual(self.transport.writes, [])
        transport = MockBluetoothTransport()
        transport.values["IR_SCENE_LOCK"] = b"\x01"
        async with VuePro(transport, settle_delay=0):
            self.assertEqual(transport.writes, [])
        self.assertEqual(transport.writes, [])
        self.assertEqual(transport.values["IR_SCENE_LOCK"], b"\x01")

    async def test_getter_decodes_both_single_byte_boolean_values(self):
        for value, payload in ((False, b"\x00"), (True, b"\x01")):
            self.transport.values["IR_SCENE_LOCK"] = payload
            self.assertIs(await self.camera.get_scene_lock(), value)
        self.assertEqual(
            self.transport.writes,
            [
                (FUNCTION, b"R_IR_SCENE_LOCK", True),
                (FUNCTION, b"R_IR_SCENE_LOCK", True),
            ],
        )
        self.assertIsInstance(p.IR_SCENE_LOCK.codec, BooleanCodec)
        self.assertIs(p.IR_SCENE_LOCK.read_evidence, Evidence.VERIFIED)
        self.assertIs(p.IR_SCENE_LOCK.write_evidence, Evidence.VERIFIED)

    async def test_setter_verifies_both_values_without_changing_scene_or_roi(self):
        self.transport.values["IR_ROI"] = b"\x64"
        for enabled, payload in ((True, b"\x01"), (False, b"\x00")):
            self.transport.writes.clear()
            result = await self.camera.set_scene_lock(enabled)
            self.assertEqual(
                self.transport.writes,
                [
                    (FUNCTION_PARAM, payload, True),
                    (FUNCTION, b"W_IR_SCENE_LOCK", True),
                    (FUNCTION, b"R_IR_SCENE_LOCK", True),
                ],
            )
            self.assertEqual(result.ack, b"\x00")
            self.assertIs(result.readback, enabled)
            self.assertEqual(result.raw_readback, payload)
            self.assertTrue(result.verified)
            self.assertFalse(result.reconnect_required)
            self.assertIs(await self.camera.get_scene(), Scene.LINEAR)
            self.assertEqual(await self.camera.get_roi(), 100)

    async def test_verification_can_be_disabled_explicitly(self):
        result = await self.camera.set_scene_lock(True, verify=False)
        self.assertEqual(result.ack, b"\x00")
        self.assertFalse(result.verified)
        self.assertIsNone(result.readback)
        self.assertEqual(
            self.transport.writes,
            [
                (FUNCTION_PARAM, b"\x01", True),
                (FUNCTION, b"W_IR_SCENE_LOCK", True),
            ],
        )
        self.assertTrue(self.camera.rpc.is_valid)

    async def test_invalid_boolean_inputs_have_no_wire_side_effects(self):
        for value in (0, 1, "True", b"\x01", None):
            with self.subTest(value=value), self.assertRaises(TypeError):
                await self.camera.set_scene_lock(value)
        self.assertEqual(self.transport.writes, [])

    async def test_malformed_readbacks_preserve_payload_and_keep_session_usable(self):
        for payload in (b"", b"\x02", b"\x00\x01", b"0"):
            self.transport.values["IR_SCENE_LOCK"] = payload
            with self.assertRaises(DecodeError) as ctx:
                await self.camera.get_scene_lock()
            self.assertEqual(ctx.exception.payload, payload)
            self.assertTrue(self.camera.rpc.is_valid)

    async def test_mismatch_is_reported_without_retry_or_restoration(self):
        self.transport.coerce["IR_SCENE_LOCK"] = b"\x00"
        with self.assertRaises(VerificationError) as ctx:
            await self.camera.set_scene_lock(True)
        self.assertIs(ctx.exception.expected, True)
        self.assertIs(ctx.exception.actual, False)
        self.assertEqual(ctx.exception.payload, b"\x00")
        self.assertEqual(len(self.transport.writes), 3)
        self.assertTrue(self.camera.rpc.is_valid)

    async def test_rejected_write_does_not_issue_verification_read(self):
        self.transport.ack = b"\xff"
        with self.assertRaises(WriteRejected) as ctx:
            await self.camera.set_scene_lock(True)
        self.assertEqual(ctx.exception.response, b"\xff")
        self.assertEqual(self.transport.values["IR_SCENE_LOCK"], b"\x00")
        self.assertEqual(len(self.transport.writes), 2)
        self.assertTrue(self.camera.rpc.is_valid)

    async def test_verification_timeout_invalidates_without_write_replay(self):
        self.camera.rpc.timeout = 0.01

        async def omit_readback(uuid, payload):
            if payload == b"R_IR_SCENE_LOCK":
                self.transport.auto_respond = False

        self.transport.on_write = omit_readback
        with self.assertRaises(RpcTimeout):
            await self.camera.set_scene_lock(True)
        self.assertEqual(self.transport.values["IR_SCENE_LOCK"], b"\x01")
        self.assertEqual(self.camera.rpc.state, SessionState.INVALID)
        self.assertFalse(self.transport.is_connected)
        with self.assertRaises(RpcTimeout):
            await self.camera.set_scene_lock(False)
        self.assertEqual(len(self.transport.writes), 3)
