# pyvuepro

An unofficial, asynchronous Python library for controlling FLIR Vue Pro thermal cameras over Bluetooth Low Energy (BLE).

Configure imaging parameters, select palettes, control recording, trigger flat-field correction (FFC), and lock the scene to suppress automatic gain control (AGC) adjustments and periodic FFC. The library is designed for applications that need programmatic control of a thermal camera, including computer vision.

**BLE is for camera control, not video streaming.** Acquire video separately through the camera's analog output or an HDMI conversion/capture setup.

## Features and compatibility

- Async Python 3.11+ API with a Bleak backend and injectable transport.
- Typed camera settings, validation, and readback verification.
- All nine Vue Pro palettes, digital zoom, image orientation, and enhancement controls.
- Scene lock and explicit FFC control.
- Capture and recording configuration, SD card status, and camera identity.
- Raw RPC access for protocol exploration, optional keepalive, and debug logging.
- Serialized transactions and fail-closed handling of ambiguous responses.

Hardware validation currently covers a **non-radiometric Vue Pro, part 436-0016-00, firmware VUE_PRO_V3.3.2**. Some features are implemented from the Android app's protocol definitions but have not yet been tested on hardware. Other models and firmware revisions are not assumed compatible.

For details, see:

- [PROTOCOL.md](https://github.com/efosmark/pyvuepro/blob/main/PROTOCOL.md) — GATT interface, wire formats, command reference, and implementation semantics.
- [HARDWARE.md](https://github.com/efosmark/pyvuepro/blob/main/HARDWARE.md) — hardware test results, firmware quirks, and outstanding experiments.

This project is independent of and not affiliated with FLIR or Teledyne.

## Installation

Install the published package (once the initial release is available):

~~~sh
python -m pip install pyvuepro
~~~

From a repository checkout, use `python -m pip install .` instead. Bleak is installed by default. On Linux, a working BlueZ Bluetooth adapter is required for hardware access. Mock or custom transports remain supported. The legacy `ble` extra remains accepted for compatibility.

## Quick start

Ensure the camera is powered, Bluetooth is enabled, and the official Android app is disconnected. Use one connection per physical camera.

Discover nearby candidates:

~~~python
import asyncio

from pyvuepro import scan


async def main():
    for device in await scan():
        print(device.name, device.address)


asyncio.run(main())
~~~

A discovery result is a candidate, not proof of model compatibility. Pass the desired address (or platform-specific identifier) to `VuePro.connect()`.

~~~python
import asyncio
import sys

from pyvuepro import VuePro


async def main(address):
    async with VuePro.connect(address, keepalive_interval=5.0) as camera:
        identity = await camera.identity()
        print(identity.part_number, identity.firmware_version)
        print("Scene:", await camera.get_scene())
        print("Palette:", await camera.get_palette())
        print("ROI:", await camera.get_roi())
        print("Scene locked:", await camera.get_scene_lock())


asyncio.run(main(sys.argv[1]))
~~~

Save the example as `inspect_camera.py` and run `python inspect_camera.py ADDRESS` with the discovered address.

`VuePro.connect()` returns an unopened async context manager. Entering the context connects and subscribes to indications; leaving it disconnects. No identity reads, clock writes, or setting changes are issued during setup. The example explicitly enables the optional read-only keepalive.

## Imaging control

The following examples assume an open `camera` context and intentionally change settings.

~~~python
from pyvuepro import Palette, Scene

await camera.set_scene(Scene.LINEAR)
await camera.set_palette(Palette.WHITE_HOT)
await camera.set_roi(100)
await camera.set_zoom(200)  # 2x

result = await camera.set_flip_vertically(True)
print(result.readback, result.verified)
~~~

| Getter / setter suffix | Value |
| --- | --- |
| `scene` | `Scene` enum |
| `palette` | `Palette` enum |
| `roi` | 10, 25, 33, 50, 66, 75, 100 |
| `scene_lock` | Boolean |
| `brightness` | 0–16383 |
| `contrast` | 0–255 |
| `dde` | −20–100 |
| `ace` | −8–8 |
| `sso` | 0–100 |
| `zoom` | 100, 200, 400 (1x, 2x, 4x) |
| `flip_horizontally`, `flip_vertically`, `led` | Boolean |
| `gain` | Read-only in the typed API |

Each suffix corresponds to `get_<suffix>()` and, except for gain, `set_<suffix>(value)`. Ranges and choices are the library's validation rules, not evidence that every value works or visibly affects every scene.

### Scene lock and FFC

Scene lock is useful when a vision pipeline needs stable intensity mapping and fewer unexpected interruptions. On the tested firmware it prevented visible automatic intensity rescaling and suppressed periodic FFC for approximately an hour.

~~~python
await camera.set_scene_lock(False)
await camera.set_scene(Scene.LINEAR)
await camera.set_palette(Palette.WHITE_HOT)
await camera.set_roi(100)
await camera.set_scene_lock(True)

assert await camera.get_scene_lock()
~~~

**Configure ROI and scene before locking.** Writing ROI, even its existing value, releases the lock. Changing from Linear to Outdoor also released it; reapplying Linear did not. The library does not automatically restore the lock.

`Scene.MANUAL` is a separate imaging mode, not the scene-lock switch. Brightness and contrast visibly affect Manual mode on the tested camera; higher raw brightness darkens WhiteHot output. See [Manual imaging observations](https://github.com/efosmark/pyvuepro/blob/main/HARDWARE.md#manual-imaging-scene). Automatic FFC was observed in both unlocked Linear and unlocked Manual.

To request FFC explicitly:

~~~python
result = await camera.perform_ffc()
print(result.ack)
~~~

Explicit FFC has been observed to actuate the shutter in Linear and Manual. When locked, the command was acknowledged and the lock remained enabled; physical actuation in that specific case has not been independently confirmed. An ACK does not indicate calibration completion or establish a safe frame-resumption time.

Periodically calibrate as needed for sensor drift. Restore the original lock state after experiments; closing the connection does not unlock the scene. A stable display mapping does not imply calibrated temperatures or fixed sensor gain and offset. See the [scene-lock experiments](https://github.com/efosmark/pyvuepro/blob/main/HARDWARE.md#scene-lock-and-ffc).

### Saving a custom scene

`await camera.save_custom_scene(1)` requests saving to custom slot 1 (or 2), overwriting that slot. This is a source-derived, ACK-only action; persistence has not been tested.

## Capture and recording

The typed API exposes photo and video formats, analog output, capture modes, timing, recording status, and tones. Reads of current settings have been exercised on hardware; the capture configuration and recording workflows remain primarily source-derived.

| Capture mode | Meaning |
| --- | --- |
| `CaptureMode.SINGLE` | One still image |
| `CaptureMode.MULTIPLE` | Periodic still images |
| `CaptureMode.TIMELAPSE` | Time-lapse recording |
| `CaptureMode.VIDEO` | Real-time video recording |

Example configuration (does not start recording):

~~~python
from pyvuepro import CaptureMode, PhotoFormat

await camera.set_photo_format(PhotoFormat.JPEG)
await camera.set_capture_mode(CaptureMode.MULTIPLE, still_period=5)
~~~

Additional methods follow the same getter/setter convention: `analog_video_format` (NTSC/PAL), `ir_video_format` (MJPEG/H264/TIFF), `photo_format` (JPEG/FFF/TIFF), `recording_mode`, `still_period`, `timelapse_period`, `playback_framerate`, `recording_tone`, `snapshot_tone`, and `recording_status`. FFF support does not imply radiometric capability.

Photo/video format, recording mode, and capture timing changes require recording to be stopped. The library checks this and raises `RecordingInProgress` rather than implicitly stopping recording.

Use `start_recording()` and `stop_recording()` for explicit control. In Single mode, the capture may finish before status verification; `start_recording(verify=False)` requests ACK-only control without retrying the capture. Neither status nor ACK proves a file was saved.

`get_sd_card_status()` returns `SDCardStatus(present, available_bytes)`. Capacity is an unsigned integer interpreted as bytes by the app; no-card status returns `None` for capacity. The two reads are not a camera-side atomic snapshot.

### Configuration that may reboot the camera

Changing recording mode or IR video file type may reboot the camera. The default `RebootPolicy.VERIFY` requires the normal ACK and readback. Alternatively, explicitly retire the session after a successful ACK:

~~~python
from pyvuepro import IRVideoFormat, RebootPolicy

result = await camera.set_ir_video_format(
    IRVideoFormat.H264,
    reboot_policy=RebootPolicy.RECONNECT_AFTER_ACK,
)
assert result.reconnect_required and not result.verified
~~~

Exit the context, reconnect when the camera is available, and read the setting back. A disconnect or timeout before the wire transaction completes is still a failure, not success. The same policy is available for `set_recording_mode()` and `set_capture_mode()`.

## Verification and connection recovery

Ordinary setters return a `WriteResult` containing the requested value, ACK, decoded readback, raw readback, and a `verified` flag. They verify semantic readback by default; use `verify=False` to request ACK-only behavior. For reboot-prone properties, ACK-only generic writes also retire the session.

An ACK of `00` means the command was accepted at the protocol level, not necessarily that the requested setting was applied.

| Outcome | What to do |
| --- | --- |
| `WriteRejected` | Inspect the rejected command; session normally remains usable. |
| `VerificationError` | Inspect actual/readback values; do not blindly repeat the write. |
| `DecodeError` | Inspect the raw bytes and codec assumptions. |
| `RpcTimeout`, transport failure, remote disconnect, known protocol desynchronization | Treat the session as invalid. Open a fresh context and inspect state before further writes. |
| `ReconnectRequired` | Open a fresh connection and explicitly verify the setting. |

The protocol has no request IDs, so only one RPC is outstanding at a time. A verified setter holds the transaction lock across the write and readback. The library never automatically retries, reconnects, replays writes, or rolls back completed changes.

For experiments, save the current configuration first. Restore scene before its dependent settings, then restore scene lock last. A timeout may occur after the camera has already applied a write.

### Connection options

| Keyword | Default | Purpose |
| --- | --- | --- |
| `timeout` | 15 s | Per-RPC deadline, including GATT writes; verification is a separate RPC |
| `connect_timeout` | 30 s | Connection/setup deadline |
| `settle_delay` | 1 s | Delay after subscriptions |
| `cleanup_timeout` | 5 s | Deadline per cleanup operation |
| `keepalive_interval` | `None` | Optional idle heartbeat interval |
| `subscribe_unknown` | `False` | Subscribe to an unidentified characteristic for diagnostics |

FLIR documents a 120-second command-inactivity timeout. For a longer session, set `keepalive_interval=5.0`. The library sends serialized, read-only DATETIME heartbeats when idle; normal RPC traffic postpones the heartbeat. A 30-minute keepalive test succeeded on the reference camera, but disconnection is still possible. The keepalive does not keep the camera's Bluetooth radio enabled after disconnecting.

Inspect `camera.rpc.is_valid`, `state`, `invalid_reason`, and `cleanup_errors` for diagnostics.

## Generic API and raw access

~~~python
from pyvuepro import properties as p

print(await camera.read(p.TAU_DDE))
await camera.write(p.TAU_DDE, 25)

print((await camera.read_raw("IR_ROI")).hex(" "))
result = await camera.write_raw("IR_ROI", b"\x32", expected=b"\x32")
raw = await camera.raw_rpc("R_IR_ROI")
~~~

The property registry provides codecs, evidence, and access metadata. `write_raw()` checks the ACK and optionally compares exact bytes; `raw_rpc()` returns an uninterpreted result. Raw commands bypass typed validation, recording guards, and reboot policies. Use them only for deliberately selected experiments.

The RPC session exposes bounded queues for change indications (`changes`), optional unknown indications (`unknown`), and unexpected results (`unexpected_results`). Consumers should stop when the session closes; the queues do not signal end-of-stream.

### Debug logging

~~~python
import logging

logger = logging.getLogger("pyvuepro.rpc")
logger.setLevel(logging.DEBUG)
logger.addHandler(logging.StreamHandler())
~~~

The library installs no logging handlers by default. RPC debug records contain function names, known payloads/responses, elapsed times, and failure outcomes. Identity, DATETIME, and unknown/experimental payloads are redacted; backend exception messages and device identifiers are not emitted by this logger. See [protocol diagnostics](https://github.com/efosmark/pyvuepro/blob/main/PROTOCOL.md#diagnostics).

## Development

~~~sh
python -m pip install -e '.[dev]'
python -m unittest discover -v
python -m mypy
python -m ruff check pyvuepro tests
python -m ruff format --check pyvuepro tests
~~~

Unit tests use an injected mock transport; they do not require a Bluetooth adapter, BlueZ, or a camera.

| Module | Responsibility |
| --- | --- |
| `transport.py` | Injectable GATT transport and Bleak discovery |
| `rpc.py` | Serialized RPCs, lifecycle, keepalive, diagnostics |
| `codecs.py`, `properties.py` | Wire encoding, typed definitions, evidence |
| `camera.py` | High-level camera API |
| `tests/fakes.py` | Mock Bluetooth transport |

When adding a feature, distinguish source-derived definitions, hardware-verified read/write behavior, and physical effects. Keep the registry, [protocol reference](PROTOCOL.md), and [hardware evidence](HARDWARE.md) consistent.
