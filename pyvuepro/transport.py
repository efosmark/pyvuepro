"""Injectable GATT boundary and optional Bleak backend.

Callbacks must run synchronously on the session's asyncio loop, as Bleak's
callbacks do. Backends using other threads must marshal callbacks to that loop.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from .constants import SERVICE

NotificationCallback = Callable[[bytes], None]
DisconnectedCallback = Callable[[], None]


class BluetoothTransport(Protocol):
    @property
    def is_connected(self) -> bool: ...

    def set_disconnected_callback(self, callback: DisconnectedCallback) -> None: ...

    async def connect(self) -> None: ...

    async def disconnect(self) -> None: ...

    async def start_notify(self, uuid: str, callback: NotificationCallback) -> None: ...

    async def stop_notify(self, uuid: str) -> None: ...

    async def write_gatt_char(
        self, uuid: str, payload: bytes, *, response: bool
    ) -> None: ...


class BleakTransport:
    def __init__(self, address: str, *, connect_timeout: float = 30.0) -> None:
        # Importing the library and using a mock require no Bluetooth dependency.
        from bleak import BleakClient

        self._disconnected: DisconnectedCallback = lambda: None
        self._client = BleakClient(
            address,
            disconnected_callback=lambda _: self._disconnected(),
            timeout=connect_timeout,
        )

    @property
    def is_connected(self) -> bool:
        return self._client.is_connected

    def set_disconnected_callback(self, callback: DisconnectedCallback) -> None:
        self._disconnected = callback

    async def connect(self) -> None:
        await self._client.connect()

    async def disconnect(self) -> None:
        await self._client.disconnect()

    async def start_notify(self, uuid: str, callback: NotificationCallback) -> None:
        await self._client.start_notify(uuid, lambda _, data: callback(bytes(data)))

    async def stop_notify(self, uuid: str) -> None:
        await self._client.stop_notify(uuid)

    async def write_gatt_char(
        self, uuid: str, payload: bytes, *, response: bool
    ) -> None:
        await self._client.write_gatt_char(uuid, payload, response=response)


@dataclass(frozen=True)
class DiscoveredCamera:
    address: str
    name: str | None
    service_advertised: bool


async def scan(*, timeout: float = 15.0) -> list[DiscoveredCamera]:
    """Scan only. A VP name is a candidate, not proof of model compatibility."""
    from bleak import BleakScanner

    devices = await BleakScanner.discover(timeout=timeout, return_adv=True)
    found: list[DiscoveredCamera] = []
    for device, advertisement in devices.values():
        advertised = SERVICE in [s.lower() for s in advertisement.service_uuids]
        name = advertisement.local_name or device.name
        if advertised or (name or "").startswith("VP"):
            found.append(DiscoveredCamera(device.address, name, advertised))
    return found
