"""An in-memory GATT peer. Never imports Bleak or accesses Bluetooth.

Palette rejection models the reported Vue Pro 436-0016-00 / VUE_PRO_V3.3.2
behavior only; it does not establish behavior on other models or firmware.
"""

import asyncio
from collections.abc import Awaitable, Callable

from pyvuepro.constants import FUNCTION, FUNCTION_PARAM, FUNCTION_RESULT


class MockBluetoothTransport:
    def __init__(self) -> None:
        self.is_connected = False
        self.callbacks: dict[str, Callable[[bytes], None]] = {}
        self.disconnected: Callable[[], None] = lambda: None
        self.writes: list[tuple[str, bytes, bool]] = []
        self.subscriptions: list[str] = []
        self.stopped: list[str] = []
        self.disconnect_count = 0
        self.values = {
            "IR_SCENE": b"Linear",
            "IR_SCENE_LOCK": b"\x00",
            "IR_ROI": b"\x0a",
            "TAU_BRIGHTNESS": b"\x00\x20",
            "TAU_CONTRAST": b"\x20",
            "LED_ENABLED": b"\x00",
            "IR_COLOR_LUT": b"WhiteHot",
            "TAU_DDE": b"\x00",
            "TAU_ACE": b"\x03",
            "TAU_SSO": b"\x07",
            "PART_NUMBER": b"test-part",
            "SERIAL_NUMBER": b"test-serial",
            "FW_VERSION": b"test-firmware",
            "FW_UPGRADE_VERSION": b"\x00",
            "DATETIME": b"26120312000000-0800",
            "IR_ZOOM": b"\x64\x00",
            "IR_GAIN": b"\x02",
            "FLIP_HORIZONTALLY": b"\x00",
            "FLIP_VERTICALLY": b"\x00",
            "ANALOG_VIDEO_TYPE": b"NTSC",
            "STILL_FILE_TYPE": b"JPEG",
            "IR_VIDEO_FILE_TYPE": b"MJPEG",
            "RECORD_MODE": b"PERIODIC_STILL",
            "RECORD_STATUS": b"\x00",
            "STILL_PERIOD": b"\x01",
            "TIMELAPSE_PERIOD": b"\x01",
            "PLAYBACK_FRAMERATE": b"\x1e",
            "RECORD_STATE_TONE": b"\x00",
            "SNAPSHOT_TONE": b"\x00",
            "SD1_CARD_PRESENT": b"\x01",
            "FREE_SD1_SPACE": (8 * 1024**3).to_bytes(8, "little"),
        }
        self.parameter = b""
        self.ack = b"\x00"
        self.coerce: dict[str, bytes] = {}
        self.auto_respond = True
        self.function_started = asyncio.Event()
        self.on_write: Callable[[str, bytes], Awaitable[None]] | None = None
        self.fail_stop = False

    def set_disconnected_callback(self, callback: Callable[[], None]) -> None:
        self.disconnected = callback

    async def connect(self) -> None:
        self.is_connected = True

    async def disconnect(self) -> None:
        self.disconnect_count += 1
        self.is_connected = False
        self.disconnected()

    async def start_notify(self, uuid: str, callback: Callable[[bytes], None]) -> None:
        self.callbacks[uuid] = callback
        self.subscriptions.append(uuid)

    async def stop_notify(self, uuid: str) -> None:
        self.stopped.append(uuid)
        if self.fail_stop:
            raise OSError("Mock stop_notify failure")
        self.callbacks.pop(uuid, None)

    def emit(self, uuid: str, payload: bytes) -> None:
        self.callbacks[uuid](payload)

    def drop_connection(self) -> None:
        self.is_connected = False
        self.disconnected()

    async def write_gatt_char(
        self, uuid: str, payload: bytes, *, response: bool
    ) -> None:
        self.writes.append((uuid, payload, response))
        if uuid == FUNCTION:
            self.function_started.set()
        if self.on_write is not None:
            await self.on_write(uuid, payload)
        if uuid == FUNCTION_PARAM:
            self.parameter = payload
        elif uuid == FUNCTION and self.auto_respond:
            function = payload.decode("ascii")
            if function.startswith("W_"):
                name = function[2:]
                result = self.ack
                if name == "IR_COLOR_LUT" and self.parameter == b"Ironbow1":
                    result = b"\xff"
                if result == b"\x00":
                    self.values[name] = self.coerce.get(name, self.parameter)
            else:
                result = self.values[function[2:]]
            # Synchronous indication before ATT completion exercises registration.
            self.emit(FUNCTION_RESULT, result)
