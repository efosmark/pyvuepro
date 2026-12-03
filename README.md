# FLIR Vue Pro Python control

An initial reusable Python 3.11+ BLE camera-control library. [PROTOCOL.md](PROTOCOL.md)
is the protocol reference and records the ongoing hardware experiments. This
implementation adds no new hardware evidence; all development checks use mocks.
BLE controls settings; video comes from the separate HDMI capture setup.

## Installation and checks

```sh
python -m pip install -e '.[ble,dev]'
python -m unittest discover -v
python -m mypy
python -m ruff check vuepro tests
python -m ruff format --check vuepro tests
```

`pip install -e .` installs the core without Bleak. Unit tests use only the
standard library and an injected `BluetoothTransport`; they need no camera,
BlueZ, or Bleak. The `ble` extra enables discovery and real connections. Use
one session per physical camera and disconnect the Android app first.

## Read settings

Supply an address discovered with `await vuepro.scan()`; the library embeds no
camera address or serial number. Nothing in this README runs automatically.

```python
from vuepro import VuePro, properties as p

async def inspect_camera(address: str) -> None:
    async with VuePro.connect(address) as camera:
        print(await camera.get_scene())
        print(await camera.get_brightness())
        print(await camera.get_contrast())
        print(await camera.read(p.TAU_DDE))
        print((await camera.read_raw("IR_ROI")).hex(" "))
        # Identity reads are explicit; the result also includes the serial number.
        identity = await camera.identity()
        print(identity.part_number, identity.firmware_version)
```

`VuePro.connect(...)` returns an unopened async context manager. Defaults are a
5-second deadline per RPC (including GATT writes), a 1-second settling delay
after subscriptions, a 30-second setup deadline, and a 5-second deadline per
cleanup operation. Each is configurable. No RPC runs during initialization.

## Explicit setting changes

```python
from vuepro import Scene, Palette

# Inside an open camera context, when you intend to change these settings:
await camera.set_scene(Scene.MANUAL)
brightness = await camera.set_brightness(8192)
contrast = await camera.set_contrast(64)
assert brightness.verified and contrast.verified
print(brightness.ack, brightness.readback, brightness.raw_readback)

# Additional independent settings:
await camera.set_roi(50)
await camera.set_led(True)
await camera.set_dde(-20)
await camera.set_ace(3)
await camera.set_sso(7)
await camera.set_palette(Palette.WHITE_HOT)
```

Save actual settings before experiments. Restore the original scene first,
then affected parameters, and verify them as described in PROTOCOL.md. The
library does not automatically restore or replay writes.

Typed setters verify semantic readback by default, while holding the same lock
as the parameter write and function write. `WriteResult[T]` exposes the ACK,
decoded readback, raw readback, and `verified`. Explicit `verify=False` skips
readback and returns `verified=False`. A mismatch raises `VerificationError`
with the requested value, actual value, and raw payload. A malformed typed
response raises `DecodeError` with its original bytes.

Use `camera.read(property)` and `camera.write(property, value)` for the generic
typed API. The initial registry includes identity, clock reads, SD card status
and free space, scene, palette, ROI, brightness, contrast, DDE/ACE/SSO, zoom,
gain reads, LED, and image flips. It enforces signedness, length, range, and
write choices. Gain writes and clock writes remain available only through raw
access. Typed ROI writes accept 10, 25, 33, 50, 66, 75, and 100; zero is not
exposed as an AGC lock.

## Connection and failure behavior

Only one RPC can be outstanding. A typed write plus its readback is one
serialized transaction. ATT completion, a write ACK of exactly `00`, and verified
application are separate stages. A zero byte returned by a read is a value.

`RpcTimeout`, cancellation after sending begins, transport failure, unexpected
or duplicate results, and remote disconnect invalidate the session. Notification
removal and disconnect are attempted; cleanup errors remain available at
`camera.rpc.cleanup_errors`. Cleanup also runs after failed setup. Cancelling
a caller waiting for the transaction lock leaves the active RPC intact.
`close()` prevents further requests, wakes result waiters, and waits for an
in-progress transport operation before cleanup. Cleanup is shielded from caller
cancellation and each cleanup operation has a deadline.

An invalid or closed session cannot be reopened. Create a fresh context with
`VuePro.connect(address)` after resolving the failure. There are no automatic
retries or write replays. Nonzero/malformed write ACKs raise `WriteRejected`
without a verification read. A received rejection, malformed typed value, or
readback mismatch does not itself lose RPC synchronization, so the session
remains usable.

The wire protocol has no transaction ID. Stray results are detected when no
result is expected and never retained for later requests. An incorrectly delayed
duplicate arriving during a subsequent request cannot be distinguished from
that request's legitimate response. A new connection after any known ambiguity
is mandatory; payload validation cannot provide correlation.

## Raw RPC and indication diagnostics

```python
raw = await camera.read_raw("IR_ROI")
# Explicit experimental write with byte-for-byte readback verification:
result = await camera.write_raw("IR_ROI", bytes([50]), expected=bytes([50]))
# Complete function name, optional raw parameter, uninterpreted result:
raw = await camera.raw_rpc("R_IR_ROI")
```

`raw_rpc()` makes no ACK assumption; `write_raw()` requires exactly `00` and
optionally verifies exact bytes. Raw writes default to ACK checking only,
because unknown properties may not support reads or may use asymmetric
encodings. Empty parameters are supported. Raw functions and properties are
explicit caller choices and can change camera state. Destructive and
model-dependent actions have no normal typed methods. An intentional FFC can
use the source-derived `write_raw("IR_DO_FFC", b"\x01")`; it is never a side
effect of another operation.

`camera.rpc.changes` contains `ChangeEvent(payload, property_name)` objects.
Names are parsed only when valid ASCII identifiers; malformed events retain
bytes and have `property_name=None`. Consumers can dequeue events and enqueue
reads through the normal API. Indication callbacks never issue RPCs.
Pass `subscribe_unknown=True` to receive unknown-characteristic indications
in `camera.rpc.unknown`. Unexpected RPC results are retained in
`camera.rpc.unexpected_results`. These queues retain the 256 most recent entries
each, dropping the oldest on overflow. They do not signal end-of-stream;
applications should stop consumers when closing the camera.

## Evidence and scope

Registry entries expose `read_evidence`, `write_evidence`, and `notes`.
`Evidence.VERIFIED` means that operation was observed for at least one value
on the owner's camera; it does not establish all values, firmware versions,
or model compatibility. Read the notes and PROTOCOL.md for the actual scope.

| Area | Current evidence |
| --- | --- |
| RPC and GATT identifiers | Hardware verified in PROTOCOL.md; implementation tested against mocks |
| Manual scene, brightness, contrast | Hardware verified for documented values; bounds source-derived |
| ROI | 10/25/50/100 applied on hardware; 33/66/75 source-derived; ACK alone insufficient |
| DDE/ACE/SSO | Documented reads verified; setters source-derived |
| Palettes and most scenes | Source-derived; Ironbow writes `Ironbow1`, reads `Ironbow`; asymmetry unverified on hardware |
| LED | Hardware toggle verified |
| Identity, SD data, zoom, image flips | Source-derived; SD free-space units unverified |
| Fixed sensor gain/offset, disabled automatic FFC, `IR_SCENE_LOCK` RPC | Unproven hypotheses; no guarantees or typed operations |

Manual mode does not establish fixed radiometric calibration or suppression of
automatic FFC. No hardware integration tests run by default. CLI commands,
recording/configuration workflows, PWM interactions, model capability detection,
and radiometry are deferred while investigation continues.

The package contains `transport.py` (injectable GATT/Bleak), `rpc.py`
(serialization and lifecycle), `codecs.py` / `properties.py` (typed definitions
and evidence), and `camera.py` (camera API). `tests/fakes.py` models Bluetooth
without accessing the adapter. Update the reference and registry together when
new evidence changes a wire definition or capability claim.
