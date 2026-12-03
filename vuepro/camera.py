"""Typed camera operations layered on the serialized RPC session."""

from dataclasses import dataclass
from typing import Generic, Self, TypeVar

from . import properties as p
from .errors import VerificationError
from .properties import Palette, Property, Scene
from .rpc import RawWriteResult, RpcSession
from .transport import BleakTransport, BluetoothTransport

T = TypeVar("T")


@dataclass(frozen=True)
class WriteResult(Generic[T]):
    requested: T
    ack: bytes
    readback: T | None
    raw_readback: bytes | None

    @property
    def verified(self) -> bool:
        return self.raw_readback is not None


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
        timeout: float = 5.0,
        settle_delay: float = 1.0,
        connect_timeout: float = 30.0,
        cleanup_timeout: float = 5.0,
        subscribe_unknown: bool = False,
    ) -> None:
        self.rpc = RpcSession(
            transport,
            timeout=timeout,
            settle_delay=settle_delay,
            connect_timeout=connect_timeout,
            cleanup_timeout=cleanup_timeout,
            subscribe_unknown=subscribe_unknown,
        )

    @classmethod
    def connect(
        cls,
        address: str,
        *,
        timeout: float = 5.0,
        settle_delay: float = 1.0,
        connect_timeout: float = 30.0,
        cleanup_timeout: float = 5.0,
        subscribe_unknown: bool = False,
    ) -> Self:
        """Return an unopened async context manager; no camera access yet."""
        return cls(
            BleakTransport(address, connect_timeout=connect_timeout),
            timeout=timeout,
            settle_delay=settle_delay,
            connect_timeout=connect_timeout,
            cleanup_timeout=cleanup_timeout,
            subscribe_unknown=subscribe_unknown,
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
        if not prop.writable:
            raise ValueError(f"{prop.name} has no typed setter")
        payload = prop.codec.encode(value)
        actual: T | None = None

        def check(raw: bytes) -> None:
            nonlocal actual
            actual = prop.codec.decode(raw)
            if actual != value:
                raise VerificationError(prop.name, value, actual, raw)

        raw_result = await self.rpc.write_checked(
            prop.name, payload, check if verify else None
        )
        return WriteResult(value, raw_result.ack, actual, raw_result.readback)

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
        return await self.write(p.IR_SCENE, scene, verify=verify)

    async def get_palette(self) -> Palette:
        return await self.read(p.IR_COLOR_LUT)

    async def set_palette(
        self, palette: Palette, *, verify: bool = True
    ) -> WriteResult[Palette]:
        return await self.write(p.IR_COLOR_LUT, palette, verify=verify)

    async def get_roi(self) -> int:
        return await self.read(p.IR_ROI)

    async def set_roi(self, value: int, *, verify: bool = True) -> WriteResult[int]:
        return await self.write(p.IR_ROI, value, verify=verify)

    async def get_brightness(self) -> int:
        return await self.read(p.TAU_BRIGHTNESS)

    async def set_brightness(
        self, value: int, *, verify: bool = True
    ) -> WriteResult[int]:
        return await self.write(p.TAU_BRIGHTNESS, value, verify=verify)

    async def get_contrast(self) -> int:
        return await self.read(p.TAU_CONTRAST)

    async def set_contrast(
        self, value: int, *, verify: bool = True
    ) -> WriteResult[int]:
        return await self.write(p.TAU_CONTRAST, value, verify=verify)

    async def set_dde(self, value: int, *, verify: bool = True) -> WriteResult[int]:
        return await self.write(p.TAU_DDE, value, verify=verify)

    async def set_ace(self, value: int, *, verify: bool = True) -> WriteResult[int]:
        return await self.write(p.TAU_ACE, value, verify=verify)

    async def set_sso(self, value: int, *, verify: bool = True) -> WriteResult[int]:
        return await self.write(p.TAU_SSO, value, verify=verify)

    async def set_led(self, enabled: bool, *, verify: bool = True) -> WriteResult[bool]:
        return await self.write(p.LED_ENABLED, enabled, verify=verify)
