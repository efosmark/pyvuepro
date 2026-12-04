"""Typed camera operations layered on the serialized RPC session."""

from dataclasses import dataclass
from typing import Generic, Literal, Self, TypeVar

from . import properties as p
from .errors import RecordingInProgress, VerificationError
from .properties import (
    Action,
    AnalogVideoFormat,
    CaptureMode,
    Evidence,
    IRVideoFormat,
    Palette,
    PhotoFormat,
    Property,
    RebootPolicy,
    RecordingMode,
    RecordingStatus,
    Scene,
)
from .rpc import RawWriteResult, RpcSession, RpcTransaction
from .transport import BleakTransport, BluetoothTransport

T = TypeVar("T")


@dataclass(frozen=True)
class WriteResult(Generic[T]):
    requested: T
    ack: bytes
    readback: T | None
    raw_readback: bytes | None
    reconnect_required: bool = False

    @property
    def verified(self) -> bool:
        return self.raw_readback is not None


@dataclass(frozen=True)
class ActionResult:
    """ACK evidence only, not proof of physical completion or persistence."""

    name: str
    ack: bytes
    evidence: Evidence


@dataclass(frozen=True)
class CaptureModeResult:
    requested: CaptureMode
    writes: tuple[WriteResult[int] | WriteResult[RecordingMode], ...]

    @property
    def verified(self) -> bool:
        # No writes means the requested recording mode was already read back.
        return all(result.verified for result in self.writes)

    @property
    def reconnect_required(self) -> bool:
        return any(result.reconnect_required for result in self.writes)


@dataclass(frozen=True)
class SDCardStatus:
    """Bytes are the app's source-derived interpretation, unverified on hardware."""

    present: bool
    available_bytes: int | None


@dataclass(frozen=True)
class Identity:
    part_number: str
    serial_number: str
    firmware_version: str
    firmware_upgrade_version: str


class VuePro:
    def __init__(
        self,
        transport: BluetoothTransport,
        *,
        timeout: float = 15.0,
        settle_delay: float = 1.0,
        connect_timeout: float = 30.0,
        cleanup_timeout: float = 5.0,
        subscribe_unknown: bool = False,
        keepalive_interval: float | None = None,
    ) -> None:
        self.rpc = RpcSession(
            transport,
            timeout=timeout,
            settle_delay=settle_delay,
            connect_timeout=connect_timeout,
            cleanup_timeout=cleanup_timeout,
            subscribe_unknown=subscribe_unknown,
            keepalive_interval=keepalive_interval,
        )

    @classmethod
    def connect(
        cls,
        address: str,
        *,
        timeout: float = 15.0,
        settle_delay: float = 1.0,
        connect_timeout: float = 30.0,
        cleanup_timeout: float = 5.0,
        subscribe_unknown: bool = False,
        keepalive_interval: float | None = None,
    ) -> Self:
        """Return an unopened async context manager; no camera access yet."""
        return cls(
            BleakTransport(address, connect_timeout=connect_timeout),
            timeout=timeout,
            settle_delay=settle_delay,
            connect_timeout=connect_timeout,
            cleanup_timeout=cleanup_timeout,
            subscribe_unknown=subscribe_unknown,
            keepalive_interval=keepalive_interval,
        )

    async def __aenter__(self) -> Self:
        await self.rpc.open()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def close(self) -> None:
        await self.rpc.close()

    async def read(self, prop: Property[T]) -> T:
        return prop.codec.decode(await self.read_raw(prop.name))

    async def write(
        self, prop: Property[T], value: T, *, verify: bool = True
    ) -> WriteResult[T]:
        """Validate, enforce capture guards, and normally verify semantic readback.

        For properties marked may_reboot, verify=False retires the connection
        after ACK rather than leaving an unverified session in use.
        On VUE_PRO_V3.3.2, writing IR_ROI (even its current value) implicitly
        clears IR_SCENE_LOCK. Linear-to-Outdoor scene changes also release it;
        reapplying Linear preserved it. See setter docstrings for tested cases.
        Same-value writes are sent; this API never automatically restores lock.
        Configure scene, ROI, and imaging settings before enabling scene lock.
        Untested setter interactions and other scene transitions remain unknown.
        """
        if not prop.writable:
            raise ValueError(f"{prop.name} has no typed setter")
        payload = prop.codec.encode(value)
        async with self.rpc.transaction() as transaction:
            return await self._write_in(
                transaction, prop, value, payload, verify=verify
            )

    async def _read_in(self, transaction: RpcTransaction, prop: Property[T]) -> T:
        return prop.codec.decode(await transaction.read_raw(prop.name))

    async def _require_stopped(self, transaction: RpcTransaction) -> None:
        if (
            await self._read_in(transaction, p.RECORD_STATUS)
            is not RecordingStatus.STOPPED
        ):
            raise RecordingInProgress(
                "Stop recording explicitly before changing capture configuration"
            )

    async def _write_in(
        self,
        transaction: RpcTransaction,
        prop: Property[T],
        value: T,
        payload: bytes,
        *,
        verify: bool,
        check_recording: bool = True,
    ) -> WriteResult[T]:
        if prop.requires_stopped and check_recording:
            await self._require_stopped(transaction)
        actual: T | None = None

        def check(raw: bytes) -> None:
            nonlocal actual
            actual = prop.codec.decode(raw)
            if actual != value:
                raise VerificationError(prop.name, value, actual, raw)

        raw_result = await transaction.write_checked(
            prop.name,
            payload,
            check if verify else None,
            disconnect_after_ack=prop.may_reboot and not verify,
        )
        return WriteResult(
            value,
            raw_result.ack,
            actual,
            raw_result.readback,
            raw_result.reconnect_required,
        )

    async def execute(self, action: Action[T], value: T) -> ActionResult:
        """Execute one explicitly selected action; do not invent a readback RPC."""
        payload = action.codec.encode(value)
        result = await self.rpc.write_checked(action.name, payload, None)
        return ActionResult(action.name, result.ack, action.evidence)

    async def perform_ffc(self) -> ActionResult:
        """Explicit FFC; ACK does not confirm physical calibration completion.

        On the tested Vue Pro, FFC is acknowledged while scene-locked and a
        subsequent explicit lock readback remains True. This method returns
        the ACK only; it does not query or change scene-lock state.
        """
        return await self.execute(p.IR_DO_FFC, 1)

    async def save_custom_scene(self, slot: Literal[1, 2]) -> ActionResult:
        """Explicitly overwrite a custom slot; ACK does not verify persistence."""
        return await self.execute(p.SAVE_CUSTOM_SCENE, slot)

    async def read_raw(self, name: str) -> bytes:
        return await self.rpc.read_raw(name)

    async def write_raw(
        self, name: str, payload: bytes, *, expected: bytes | None = None
    ) -> RawWriteResult:
        return await self.rpc.write_raw(name, payload, expected=expected)

    async def raw_rpc(self, function: str, parameter: bytes | None = None) -> bytes:
        return await self.rpc.raw_rpc(function, parameter)

    async def identity(self) -> Identity:
        return Identity(
            part_number=await self.read(p.PART_NUMBER),
            serial_number=await self.read(p.SERIAL_NUMBER),
            firmware_version=await self.read(p.FW_VERSION),
            firmware_upgrade_version=await self.read(p.FW_UPGRADE_VERSION),
        )

    async def get_scene(self) -> Scene:
        return await self.read(p.IR_SCENE)

    async def set_scene(
        self, scene: Scene, *, verify: bool = True
    ) -> WriteResult[Scene]:
        """Select a scene; changing scenes can release scene lock on VUE_PRO_V3.3.2.

        Linear-to-Outdoor released the lock; reapplying Linear preserved it in
        hardware tests. Other transitions remain uncharacterized. Same-value
        writes are sent, with no automatic lock restoration. Configure scene,
        ROI, and other imaging settings before enabling scene lock.
        """
        return await self.write(p.IR_SCENE, scene, verify=verify)

    async def get_scene_lock(self) -> bool:
        """Read lock state; ROI writes and scene changes can clear it on tested firmware."""
        return await self.read(p.IR_SCENE_LOCK)

    async def set_scene_lock(
        self, enabled: bool, *, verify: bool = True
    ) -> WriteResult[bool]:
        """Explicit scene locking; configure scene, ROI, and imaging settings first.

        Visually prevents automatic intensity rescaling and suppresses automatic
        FFC under tested conditions, without changing scene or ROI. ROI writes,
        including same-value writes, unlock; Linear-to-Outdoor also unlocked,
        while reapplying Linear preserved lock on VUE_PRO_V3.3.2. Brightness,
        contrast, DDE/ACE/SSO, zoom, flips, palettes, and explicit FFC preserved
        lock in reported tests. The library never automatically restores it.
        Untested setters/transitions, temperature-triggered FFC, quantitative
        AGC behavior, and power-cycle persistence remain uncharacterized.
        """
        return await self.write(p.IR_SCENE_LOCK, enabled, verify=verify)

    async def get_palette(self) -> Palette:
        return await self.read(p.IR_COLOR_LUT)

    async def set_palette(
        self, palette: Palette, *, verify: bool = True
    ) -> WriteResult[Palette]:
        """Set palette; scene lock was preserved in VUE_PRO_V3.3.2 hardware tests."""
        return await self.write(p.IR_COLOR_LUT, palette, verify=verify)

    async def get_roi(self) -> int:
        return await self.read(p.IR_ROI)

    async def set_roi(self, value: int, *, verify: bool = True) -> WriteResult[int]:
        """Set ROI; even same-value writes disable scene lock on VUE_PRO_V3.3.2.

        Same-value writes are sent. Verification reads ROI only; the library
        never automatically re-enables the lock. Configure ROI before enabling
        it, or call get_scene_lock() explicitly to inspect the firmware side effect.
        """
        return await self.write(p.IR_ROI, value, verify=verify)

    async def get_brightness(self) -> int:
        return await self.read(p.TAU_BRIGHTNESS)

    async def set_brightness(
        self, value: int, *, verify: bool = True
    ) -> WriteResult[int]:
        """Set brightness; scene lock was preserved in VUE_PRO_V3.3.2 hardware tests."""
        return await self.write(p.TAU_BRIGHTNESS, value, verify=verify)

    async def get_contrast(self) -> int:
        return await self.read(p.TAU_CONTRAST)

    async def set_contrast(
        self, value: int, *, verify: bool = True
    ) -> WriteResult[int]:
        """Set contrast; scene lock was preserved in VUE_PRO_V3.3.2 hardware tests."""
        return await self.write(p.TAU_CONTRAST, value, verify=verify)

    async def set_dde(self, value: int, *, verify: bool = True) -> WriteResult[int]:
        """Set DDE; scene lock was preserved in VUE_PRO_V3.3.2 hardware tests."""
        return await self.write(p.TAU_DDE, value, verify=verify)

    async def set_ace(self, value: int, *, verify: bool = True) -> WriteResult[int]:
        """Set ACE; scene lock was preserved in VUE_PRO_V3.3.2 hardware tests."""
        return await self.write(p.TAU_ACE, value, verify=verify)

    async def set_sso(self, value: int, *, verify: bool = True) -> WriteResult[int]:
        """Set SSO; scene lock was preserved in VUE_PRO_V3.3.2 hardware tests."""
        return await self.write(p.TAU_SSO, value, verify=verify)

    async def set_led(self, enabled: bool, *, verify: bool = True) -> WriteResult[bool]:
        return await self.write(p.LED_ENABLED, enabled, verify=verify)

    async def get_dde(self) -> int:
        return await self.read(p.TAU_DDE)

    async def get_ace(self) -> int:
        return await self.read(p.TAU_ACE)

    async def get_sso(self) -> int:
        return await self.read(p.TAU_SSO)

    async def get_led(self) -> bool:
        return await self.read(p.LED_ENABLED)

    async def get_zoom(self) -> int:
        """Zoom in wire percent: 100, 200, 400 are 1x, 2x, 4x."""
        return await self.read(p.IR_ZOOM)

    async def set_zoom(self, value: int, *, verify: bool = True) -> WriteResult[int]:
        """Set digital zoom; scene lock was preserved in VUE_PRO_V3.3.2 hardware tests."""
        return await self.write(p.IR_ZOOM, value, verify=verify)

    async def get_gain(self) -> int:
        """Read only: app's gain-write capability excludes the target non-RAD model."""
        return await self.read(p.IR_GAIN)

    async def get_flip_horizontally(self) -> bool:
        return await self.read(p.FLIP_HORIZONTALLY)

    async def set_flip_horizontally(
        self, enabled: bool, *, verify: bool = True
    ) -> WriteResult[bool]:
        """Set horizontal flip; scene lock was preserved in VUE_PRO_V3.3.2 tests."""
        return await self.write(p.FLIP_HORIZONTALLY, enabled, verify=verify)

    async def get_flip_vertically(self) -> bool:
        return await self.read(p.FLIP_VERTICALLY)

    async def set_flip_vertically(
        self, enabled: bool, *, verify: bool = True
    ) -> WriteResult[bool]:
        """Set vertical flip; scene lock was preserved in VUE_PRO_V3.3.2 tests."""
        return await self.write(p.FLIP_VERTICALLY, enabled, verify=verify)

    async def get_analog_video_format(self) -> AnalogVideoFormat:
        return await self.read(p.ANALOG_VIDEO_TYPE)

    async def set_analog_video_format(
        self, value: AnalogVideoFormat, *, verify: bool = True
    ) -> WriteResult[AnalogVideoFormat]:
        """Select output only; the app's additional FFC remains an explicit action."""
        return await self.write(p.ANALOG_VIDEO_TYPE, value, verify=verify)

    async def get_photo_format(self) -> PhotoFormat:
        return await self.read(p.STILL_FILE_TYPE)

    async def set_photo_format(
        self, value: PhotoFormat, *, verify: bool = True
    ) -> WriteResult[PhotoFormat]:
        return await self.write(p.STILL_FILE_TYPE, value, verify=verify)

    async def get_ir_video_format(self) -> IRVideoFormat:
        return await self.read(p.IR_VIDEO_FILE_TYPE)

    @staticmethod
    def _verify_policy(policy: RebootPolicy) -> bool:
        if not isinstance(policy, RebootPolicy):
            raise TypeError("Expected RebootPolicy")
        return policy is RebootPolicy.VERIFY

    async def set_ir_video_format(
        self,
        value: IRVideoFormat,
        *,
        reboot_policy: RebootPolicy = RebootPolicy.VERIFY,
    ) -> WriteResult[IRVideoFormat]:
        return await self.write(
            p.IR_VIDEO_FILE_TYPE, value, verify=self._verify_policy(reboot_policy)
        )

    async def get_recording_status(self) -> RecordingStatus:
        return await self.read(p.RECORD_STATUS)

    async def set_recording_status(
        self, value: RecordingStatus, *, verify: bool = True
    ) -> WriteResult[RecordingStatus]:
        return await self.write(p.RECORD_STATUS, value, verify=verify)

    async def start_recording(
        self, *, verify: bool = True
    ) -> WriteResult[RecordingStatus]:
        """Explicit STARTED command, including single capture in Single mode.

        Single capture may already be STOPPED at readback; this is reported as
        a mismatch, never retried. verify=False requests ACK-only control.
        """
        return await self.set_recording_status(RecordingStatus.STARTED, verify=verify)

    async def stop_recording(
        self, *, verify: bool = True
    ) -> WriteResult[RecordingStatus]:
        return await self.set_recording_status(RecordingStatus.STOPPED, verify=verify)

    async def get_recording_mode(self) -> RecordingMode:
        return await self.read(p.RECORD_MODE)

    async def set_recording_mode(
        self,
        value: RecordingMode,
        *,
        reboot_policy: RebootPolicy = RebootPolicy.VERIFY,
    ) -> WriteResult[RecordingMode]:
        return await self.write(
            p.RECORD_MODE, value, verify=self._verify_policy(reboot_policy)
        )

    async def get_still_period(self) -> int:
        return await self.read(p.STILL_PERIOD)

    async def set_still_period(
        self, seconds: int, *, verify: bool = True
    ) -> WriteResult[int]:
        """0 selects Single; 1..60 seconds select Multiple when in PERIODIC_STILL."""
        return await self.write(p.STILL_PERIOD, seconds, verify=verify)

    async def get_timelapse_period(self) -> int:
        return await self.read(p.TIMELAPSE_PERIOD)

    async def set_timelapse_period(
        self, seconds: int, *, verify: bool = True
    ) -> WriteResult[int]:
        return await self.write(p.TIMELAPSE_PERIOD, seconds, verify=verify)

    async def get_playback_framerate(self) -> int:
        return await self.read(p.PLAYBACK_FRAMERATE)

    async def set_playback_framerate(
        self, fps: int, *, verify: bool = True
    ) -> WriteResult[int]:
        return await self.write(p.PLAYBACK_FRAMERATE, fps, verify=verify)

    async def get_recording_tone(self) -> bool:
        return await self.read(p.RECORD_STATE_TONE)

    async def set_recording_tone(
        self, enabled: bool, *, verify: bool = True
    ) -> WriteResult[bool]:
        return await self.write(p.RECORD_STATE_TONE, enabled, verify=verify)

    async def get_snapshot_tone(self) -> bool:
        return await self.read(p.SNAPSHOT_TONE)

    async def set_snapshot_tone(
        self, enabled: bool, *, verify: bool = True
    ) -> WriteResult[bool]:
        return await self.write(p.SNAPSHOT_TONE, enabled, verify=verify)

    async def get_sd_card_present(self) -> bool:
        return await self.read(p.SD1_CARD_PRESENT)

    async def get_available_capacity(self) -> int:
        """Unsigned free capacity; app interprets bytes, hardware units unverified."""
        return await self.read(p.FREE_SD1_SPACE)

    async def get_sd_card_status(self) -> SDCardStatus:
        async with self.rpc.transaction() as transaction:
            present = await self._read_in(transaction, p.SD1_CARD_PRESENT)
            if not present:
                return SDCardStatus(False, None)
            available = await self._read_in(transaction, p.FREE_SD1_SPACE)
            return SDCardStatus(True, available)

    async def get_capture_mode(self) -> CaptureMode:
        """Read the two-property UI interpretation without interleaved local RPCs."""
        async with self.rpc.transaction() as transaction:
            mode = await self._read_in(transaction, p.RECORD_MODE)
            if mode is RecordingMode.PERIODIC:
                period = await self._read_in(transaction, p.STILL_PERIOD)
                return CaptureMode.SINGLE if period == 0 else CaptureMode.MULTIPLE
            return (
                CaptureMode.TIMELAPSE
                if mode is RecordingMode.TIMELAPSE
                else CaptureMode.VIDEO
            )

    async def set_capture_mode(
        self,
        mode: CaptureMode,
        *,
        still_period: int | None = None,
        reboot_policy: RebootPolicy = RebootPolicy.VERIFY,
    ) -> CaptureModeResult:
        """Configure the source-derived UI mode; never start recording implicitly.

        Multiple defaults to one second. The period is written/verified before
        a necessary RECORD_MODE write, because that last write may reboot.
        Completed writes are not rolled back if a later RPC fails.
        """
        if not isinstance(mode, CaptureMode):
            raise TypeError("Expected CaptureMode")
        verify_mode = self._verify_policy(reboot_policy)
        period: int | None = None
        if mode is CaptureMode.MULTIPLE:
            period = 1 if still_period is None else still_period
            if type(period) is not int or not 1 <= period <= 60:
                raise ValueError(
                    "Multiple requires a still period from 1 to 60 seconds"
                )
        elif still_period is not None:
            raise ValueError("still_period is only accepted for Multiple capture mode")
        elif mode is CaptureMode.SINGLE:
            period = 0
        target = {
            CaptureMode.SINGLE: RecordingMode.PERIODIC,
            CaptureMode.MULTIPLE: RecordingMode.PERIODIC,
            CaptureMode.TIMELAPSE: RecordingMode.TIMELAPSE,
            CaptureMode.VIDEO: RecordingMode.REALTIME_VIDEO,
        }[mode]
        writes: list[WriteResult[int] | WriteResult[RecordingMode]] = []
        async with self.rpc.transaction() as transaction:
            await self._require_stopped(transaction)
            current = await self._read_in(transaction, p.RECORD_MODE)
            if period is not None:
                writes.append(
                    await self._write_in(
                        transaction,
                        p.STILL_PERIOD,
                        period,
                        p.STILL_PERIOD.codec.encode(period),
                        verify=True,
                        check_recording=False,
                    )
                )
            if current is not target:
                writes.append(
                    await self._write_in(
                        transaction,
                        p.RECORD_MODE,
                        target,
                        p.RECORD_MODE.codec.encode(target),
                        verify=verify_mode,
                        check_recording=False,
                    )
                )
        return CaptureModeResult(mode, tuple(writes))
