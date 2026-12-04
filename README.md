# pyvuepro

An initial reusable Python 3.11+ BLE camera-control library. [PROTOCOL.md](PROTOCOL.md)
is the protocol reference and records the owner's ongoing hardware experiments.
Development checks use mocks and do not contact the physical camera.
BLE controls settings; video comes from the separate HDMI capture setup.

The feature reference is FLIR UAS 2 Android 2.2.4, targeting Vue Pro firmware
`VUE_PRO_V3.3.2`, part `436-0016-00` (non-RAD). The evidence table below distinguishes
the owner's hardware-verified results from source-derived functionality.
The library performs no automatic identity checks or state-changing tests.

## Installation and checks

```sh
python -m pip install -e '.[ble,dev]'
python -m unittest discover -v
python -m mypy
python -m ruff check pyvuepro tests
python -m ruff format --check pyvuepro tests
```

`pip install -e .` installs the core without Bleak. Unit tests use only the
standard library and an injected `BluetoothTransport`; they need no camera,
BlueZ, or Bleak. The `ble` extra enables discovery and real connections. Use
one session per physical camera and disconnect the Android app first.

## Read settings

Supply an address discovered with `await pyvuepro.scan()`; the library embeds no
camera address or serial number. Nothing in this README runs automatically.

```python
from pyvuepro import VuePro, properties as p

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
15-second deadline per RPC (including GATT writes), a 1-second settling delay
after subscriptions, a 30-second setup deadline, and a 5-second deadline per
cleanup operation. Each is configurable. No RPC runs during initialization.
For example, `VuePro.connect(address, timeout=30.0)` changes the RPC deadline.
An ordinary verified setter has separate write and verification-read deadlines.

## Optional RPC debug logging

The library uses the standard `pyvuepro.rpc` logger at DEBUG level and installs
no handlers or global logging configuration. To opt in without enabling verbose
Bluetooth backend logs:

```python
import logging

logger = logging.getLogger("pyvuepro.rpc")
logger.setLevel(logging.DEBUG)
logger.addHandler(logging.StreamHandler())
```

Records include function names, known setting/action payloads and responses as
hex, and monotonic elapsed time per RPC. Timeout, cancellation, invalidation,
and transport failures are also recorded. Elapsed times cover the wire exchange
through response/failure detection, excluding queue wait and failure cleanup;
write/readback pairs produce separate RPC records. A logged response records
wire completion, independently of semantic readback verification.

Identity responses, DATETIME (including timezone), and unknown/experimental
payloads remain `<redacted>` even at DEBUG. Device names/addresses and backend
exception messages are not logged by this logger. Functions and elapsed times
remain visible for redacted RPCs. Normal application logging levels produce no
RPC diagnostics; logging does not trigger camera queries or retries.

## Optional Bluetooth keepalive

FLIR documents a 120-second command-inactivity timeout for the Vue Pro Bluetooth
radio. The Android app's source reads DATETIME every 5000 ms while visible or in
Show Mode, after initialization (`pingKiteIfInShowMode()`). This is documentation
and source evidence; pyvuepro's keepalive has not yet been validated on hardware.

`keepalive_interval` defaults to `None`, preserving the previous behavior. To
opt in, supply a finite positive interval in seconds:

```python
async with VuePro.connect(address, keepalive_interval=5.0) as camera:
    # Reads and explicitly requested writes work normally while the context is open.
    print(await camera.get_scene())
```

The same parameter is accepted by `VuePro(mock_transport, ...)` and `RpcSession`.
The task starts only after subscriptions and settling complete, waits a full
interval, and issues read-only `R_DATETIME` through the existing serialized RPC
mechanism. It never writes the clock or sends a camera-side persistence command.
Monotonic time measures inactivity. A successfully completed wire exchange
(ATT completion plus its correlated result) postpones the next heartbeat;
this records channel activity independently of typed decoding or whether a
setting was applied. Change indications alone do not postpone it. Inactivity
is checked again after acquiring the transaction lock, so traffic completing
while the heartbeat waits suppresses a redundant read. A heartbeat cannot
interrupt a write/readback pair or a compound capture transaction.

Keepalive failure uses the same timeout/invalidation rules as foreground RPCs:
the session is invalidated and disconnect is attempted, with the cause retained
in `camera.rpc.invalid_reason`. There are no automatic retries or reconnects.
Closing, remote disconnect, and configuration retirement stop the task; normal
`close()` waits for it and transport cleanup. No task is started after failed
setup. Choose an interval comfortably below 120 seconds; scheduling delays and
long-held transactions can delay a heartbeat, so continued radio availability
is not guaranteed.

Keepalive operates only while this connection is open. **The camera may still
disable its Bluetooth radio after disconnecting.** No camera-side Persistent
Bluetooth property has been independently established or added to the library.

## Explicit setting changes

```python
from pyvuepro import Scene, Palette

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
typed API. Every existing writable setting has symmetric convenience helpers:
`get_`/`set_scene`, `scene_lock`, `palette`, `roi`, `brightness`, `contrast`, `dde`, `ace`,
`sso`, `led`, `zoom`, `flip_horizontally`, and `flip_vertically`. Zoom uses
100/200/400 for 1x/2x/4x. The registry enforces signedness, length, range, and
write choices. Identity and SD properties remain read-only; clock writes remain
raw-only. `get_gain()` preserves the earlier verified read, but gain writes
remain raw-only because the app's gain capability excludes this non-RAD target.
Typed ROI writes accept 10, 25, 33, 50, 66, 75, and 100; zero is not an AGC lock.

## Scene locking

`IR_SCENE_LOCK` is now a hardware-verified standalone Boolean property on Vue Pro
**436-0016-00 / VUE_PRO_V3.3.2**. Read/write values `00` (unlocked) and `01`
(locked), successful ACK `00`, and both readbacks were verified. Use the typed
helpers for explicit control inside an open camera context:

```python
from pyvuepro import Scene

# Configure the desired scene, ROI, and other imaging parameters before locking.
await camera.set_scene(Scene.LINEAR)  # Scene changes can release an existing lock.
await camera.set_roi(100)  # Unlocks even when ROI is already 100.
# Apply any other desired imaging settings here, before enabling the lock.
locked = await camera.get_scene_lock()
result = await camera.set_scene_lock(True)
assert result.verified and result.readback is True
# To unlock explicitly: await camera.set_scene_lock(False)
```

The setter uses the existing Boolean codec, serialized RPC path, and default
semantic readback verification. `verify=False` requests ACK-only control. It
preserves the selected scene and ROI; it does not select Linear or change ROI
on your behalf. Connection setup and close never automatically enable or
disable scene locking.

**Configure scene, ROI, and other imaging parameters before enabling scene
lock.** Hardware testing confirmed that writing ROI implicitly disables the
lock, even when writing its existing value. **Changing scenes can also release
the lock:** Linear → Outdoor did so, while reapplying Linear preserved it.
Other scene transitions are uncharacterized. The library sends same-value
writes and never automatically restores scene lock after ROI or scene writes,
preserving native firmware semantics. ROI verification reads ROI only; call
`get_scene_lock()` explicitly to inspect the lock state.

The owner completed 12 setter interaction tests on **VUE_PRO_V3.3.2**, all
succeeding with verified property readback:

| Operation | Observed scene-lock effect |
| --- | --- |
| IR_ROI, including the existing value | Releases lock |
| IR_SCENE: Linear → Outdoor | Releases lock |
| IR_SCENE: reapply Linear | Preserves lock |
| Brightness, contrast, DDE, ACE, SSO | Preserve lock |
| Digital zoom, horizontal flip, vertical flip | Preserve lock |

Previous tests also confirmed that palette changes and explicit FFC commands
preserve lock. These findings cover the reported test conditions; they do not
establish every possible value/transition or behavior on other firmware.

Visual inspection confirmed that enabling scene lock prevents automatic
intensity rescaling when the thermal scene changes. This is a qualitative
hardware observation; the quantitative transfer function and fixed sensor
gain/offset remain uncharacterized.

**Scene locking suppressed automatic FFC for approximately 60 minutes in the
tested Linear scene with ROI 100.** Under previously observed unlocked
conditions, automatic FFC occurred approximately every 240 seconds. Unlocking
immediately produced an audible shutter activation. This is verification under
the tested conditions, not a guarantee of indefinite suppression.

Explicit `IR_DO_FFC` while locked returned ACK `00`; a subsequent lock readback
confirmed the lock remained enabled. `perform_ffc()` itself returns the ACK
without adding that lock read. This observation does not establish physical
calibration completion. Temperature-triggered FFC behavior, quantitative AGC
behavior, persistence across power cycles, untested setter interactions, and
other scene transitions remain to be independently characterized. The app's
exclusion of Scene Lock from Vue Pro PWM choices
remains a source observation; the standalone RPC is independently verified,
and PWM scene-lock mapping support remains unverified.

## Capture, output, and recording

The following API is source-derived from the Vue Pro app branch. Each setting
below has a matching `get_...()` method; `set_capture_mode()` returns a
`CaptureModeResult` describing its component writes.

```python
from pyvuepro import AnalogVideoFormat, CaptureMode, IRVideoFormat, PhotoFormat

# Explicit changes inside an open context, with recording already stopped:
await camera.set_analog_video_format(AnalogVideoFormat.PAL)  # or NTSC
await camera.set_photo_format(PhotoFormat.JPEG)             # JPEG, FFF, TIFF
await camera.set_ir_video_format(IRVideoFormat.H264)        # MJPEG, H264, TIFF
await camera.set_capture_mode(CaptureMode.MULTIPLE, still_period=5)
await camera.set_timelapse_period(2)    # 1..60 seconds
await camera.set_playback_framerate(30) # 1..60 frames/s
await camera.set_recording_tone(True)
await camera.set_snapshot_tone(False)

# These are separate, explicit operations:
await camera.perform_ffc()
await camera.save_custom_scene(1)       # 1 or 2; overwrites that slot
await camera.start_recording()
await camera.stop_recording()
```

These snippets are independent usage examples, not an automatic hardware test
or a guaranteed sequence across a camera reboot. Analog format selection may
disrupt capture. The app also queues FFC after analog selection; the library
keeps FFC explicit because that side effect has not been shown necessary.
FFF format selection does not establish radiometric capability on this target.

The Single/Multiple distinction was traced through both settings and dashboard
source before implementing `CaptureMode`:

| CaptureMode | RecordingMode / wire value | STILL_PERIOD |
| --- | --- | --- |
| SINGLE | PERIODIC / `PERIODIC_STILL` | 0 |
| MULTIPLE | PERIODIC / `PERIODIC_STILL` | 1..60 seconds; default 1 |
| TIMELAPSE | TIMELAPSE / `TIMELAPSE` | Unchanged |
| VIDEO | REALTIME_VIDEO / `REALTIME_VIDEO` | Unchanged |

`get_recording_mode()` / `set_recording_mode(RecordingMode...)` expose the
underlying three wire modes. `get_capture_mode()` reads the period when needed.
`set_still_period(0)` selects Single semantics while already in PERIODIC mode;
1..60 selects Multiple. The high-level setter verifies the period before any
necessary RECORD_MODE write and skips that mode write if already in the right
wire mode. Time Lapse and Video leave period/framerate settings unchanged.
These choices follow source-derived behavior, not new hardware observations.

Photo/video formats, recording mode, still/timelapse periods, and playback
framerate require STOPPED. The typed API checks RECORD_STATUS under the same
transaction lock and raises `RecordingInProgress` if recording is active. It
never stops or starts recording as a side effect. Composite changes hold that
lock across all RPCs; camera-side state can still change independently. A later
failure can leave earlier writes applied; no rollback or replay occurs.

`get_recording_status()` returns `RecordingStatus.STOPPED` or `STARTED`.
`start_recording()` and `stop_recording()` send explicit 1/0 commands rather
than toggling cached state. Both verify readback by default. In Single mode a
completed capture may already read STOPPED; strict verification reports a
`VerificationError` without retrying. `start_recording(verify=False)` explicitly
requests ACK-only control when that is appropriate. Neither status nor ACK
proves a file was saved. No Vue Pro `RECORD_SNAPSHOT` operation is assumed.

`perform_ffc()` and `save_custom_scene(slot)` return `ActionResult`, containing
the ACK and action evidence. Explicit FFC is hardware-verified in Linear and
Manual on VUE_PRO_V3.3.2; custom scene saving remains source-derived.
They do not issue nonexistent readback requests,
select a scene, or claim physical FFC completion or saved-scene persistence.
All 14 official scene modes and the additional verified `Scene.MANUAL` remain
available. Manual does not prove automatic FFC is suppressed.

## Reboot-prone configuration

`set_recording_mode()`, `set_ir_video_format()`, and `set_capture_mode()` accept
`reboot_policy=RebootPolicy.VERIFY` by default. This preserves strict ACK and
readback handling: a timeout/disconnect is an error and invalidates the session.
Reboot conditions/timing on VUE_PRO_V3.3.2 remain unverified; successful immediate
readback does not establish that a delayed reboot will never occur.

To deliberately retire the connection after an acknowledged write:

```python
from pyvuepro import IRVideoFormat, RebootPolicy

result = await camera.set_ir_video_format(
    IRVideoFormat.H264,
    reboot_policy=RebootPolicy.RECONNECT_AFTER_ACK,
)
assert result.reconnect_required and not result.verified
# Leave this context. Once the camera is available, open a fresh context and
# explicitly read get_ir_video_format() to verify application. Never replay it.
```

This policy still requires successful ATT completion and exactly `00`. It then
invalidates and disconnects the session while holding the transaction lock,
skips readback, and returns an unverified result. Subsequent calls on that
session raise `ReconnectRequired`. A disconnect before the transaction completes
is still an ambiguous failure, even if an ACK arrived before ATT completion.
There is no timeout-as-success behavior, automatic reconnect, or write replay.
For composite capture changes the period is verified before the mode write;
the policy retires the session only when a mode write was necessary.

The generic `write(p.RECORD_MODE, ..., verify=False)` and corresponding video
property also retire the session after ACK, using `Property.may_reboot` metadata.
Ordinary settings with `verify=False` keep the existing ACK-only behavior.
Raw access remains explicitly uninterpreted and does not apply typed property
guards or reboot policy; callers must manage those workflows themselves.

## SD card information

`get_sd_card_present()` returns a bool. `get_available_capacity()` returns the
exact unsigned 64-bit free-space integer (first eight little-endian bytes).
The app interprets this as bytes; those units remain source-derived rather
than hardware-verified. `get_sd_card_status()` reads status and capacity under
one lock and returns `SDCardStatus(present, available_bytes)`. An absent card
has `available_bytes=None` and skips the free-space read; a present card with
zero available bytes remains distinct. The pair is not a camera-side atomic
snapshot, and no total-card-capacity property is implied.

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
explicit caller choices and can change camera state. Destructive and unsupported
model-dependent actions have no normal typed methods. Prefer `perform_ffc()`
and `save_custom_scene()` for the source-derived actions now implemented;
`write_raw("IR_DO_FFC", b"\x01")` remains available for deliberate experiments.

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

Registry entries expose `read_evidence`, `write_evidence`, `notes`, `may_reboot`,
and `requires_stopped`. Actions expose their own `evidence` and `notes`.
`Evidence.VERIFIED` means that operation was observed for at least one value
on the owner's camera; it does not establish all values, firmware versions,
or model compatibility. Read the notes and PROTOCOL.md for the actual scope.

| Area | Current evidence |
| --- | --- |
| RPC and GATT identifiers | Hardware verified in PROTOCOL.md; implementation tested against mocks |
| Manual scene, brightness, contrast | Hardware verified for documented values; bounds source-derived |
| ROI | 10/25/50/100 applied on hardware; 33/66/75 source-derived; ACK alone insufficient |
| DDE/ACE/SSO | Tested values below hardware-verified for writes, semantic readback, and restoration; image-processing effects remain scene-dependent |
| Palettes | All nine read/write hardware-verified on 436-0016-00 / VUE_PRO_V3.3.2, with successful ACKs, requested readbacks, and visual confirmation |
| Most scenes | Source-derived; Manual and Linear have documented hardware observations |
| LED | Hardware toggle verified |
| Zoom and image flips | Tested values below hardware-verified for writes/readbacks/restoration, with visual zoom and orientation confirmation |
| Identity and SD data | Source-derived; SD free-space units unverified |
| Capture modes, recording, formats, periods/framerates, tones | Source-derived; no new hardware tests |
| Explicit manual FFC | Hardware-verified in Linear and Manual on VUE_PRO_V3.3.2: ACK `00` plus audible physical shutter activation; ACK alone does not confirm calibration completion |
| Scene locking | Boolean reads/writes and qualitative intensity-rescaling suppression verified on 436-0016-00 / VUE_PRO_V3.3.2; automatic FFC suppressed for approximately 60 minutes in locked Linear / ROI 100; ROI writes (including same-value) and Linear → Outdoor release lock; tested preserving operations listed above |
| Saving custom scenes | Source-derived ACK-only action; persistence unverified |
| Fixed sensor gain/offset, quantitative AGC transfer function, automatic FFC suppression from Manual alone | Unverified; qualitative intensity-rescaling suppression with scene lock does not establish these behaviors |

The owner completed 22 setter tests on Vue Pro **436-0016-00 / VUE_PRO_V3.3.2**,
all passing semantic readback and restoration of original values:

| Property | Hardware-verified tested values |
| --- | --- |
| IR_ZOOM | 100, 200, 400 |
| TAU_DDE | -20, 0, 25, 50, 100 |
| TAU_ACE | -8, -4, 0, 4, 8 |
| TAU_SSO | 0, 25, 50, 75, 100 |
| FLIP_HORIZONTALLY | True, False |
| FLIP_VERTICALLY | True, False |

Visual inspection confirmed zoom and orientation changes. ACE and SSO showed
no apparent visual changes in Linear mode during these tests. Their parameter
writes/readbacks are verified; image-processing effects remain scene-dependent
and need further characterization. This report does not establish a visual DDE
effect or validate untested intermediate values or other firmware/models.

Combined write-plus-verification latency ranged from **1.295 to 3.366 seconds**,
with many measurements near **2.767 seconds**. These observations are not a
guaranteed latency bound and do not identify a cause for the timing pattern.
The configurable 15-second RPC deadline and existing failure handling remain
unchanged; the debug logger reports each constituent RPC separately.

For the tested Vue Pro part/firmware, `Palette.IRONBOW` writes ASCII `Ironbow`
and reads back ASCII `Ironbow`. The owner measured ACK `00` and confirmed the
palette on HDMI; ASCII `Ironbow1` was rejected with `FF`. All nine palettes
(WhiteHot, BlackHot, GreenHot, Fusion, Ironbow, Lava, Arctic, GreyRed, InstAlert)
are now verified for reading and writing, with successful ACKs, requested
readbacks, and visual confirmation. The owner reports that Ironbow
selection in the official Android app fails to change the palette as well.
This corrects the earlier source-derived write alias. Generic `EnumCodec` alias
support remains available for future model-specific use; the results do not
establish whether `Ironbow1` is accepted on other camera families or firmware.

An earlier Arctic write applied at the camera, but its verification read timed
out with the former five-second RPC deadline. Reconnection confirmed Arctic
was applied; a subsequent complete nine-palette test succeeded. The default
RPC timeout is now 15 seconds to allow more time for responses. This does not
turn a timeout into success: the session is still invalidated, and a new
connection is required before reading back or issuing further commands. Writes
are never automatically replayed after a verification failure.

The owner executed three explicit FFC commands in each scene on Vue Pro
**VUE_PRO_V3.3.2**. All six returned ACK `00` and produced audible physical
shutter activations:

| Scene | RPC completion latency (seconds) |
| --- | --- |
| Linear | 0.426, 0.648, 0.113 |
| Manual | 0.765, 0.496, 0.739 |

Explicit FFC works in both Linear and Manual. These timings describe RPC
completion, and an acknowledgement must not be interpreted as confirmation
that physical calibration has completed. The audible activations were separate
physical observations. **Automatic FFC suppression in Manual remains unverified.**
Other scenes/firmware and physical calibration completion timing remain
uncharacterized. A separate test while scene-locked now confirms ACK `00` with
the lock retained on subsequent readback; the six timings above do not measure
that locked case or establish physical calibration completion.

Manual mode does not establish fixed radiometric calibration or suppression of
automatic FFC. No hardware integration tests run by default. PWM configuration
remains deferred: mappings appear global per function, and the app's PWM/direct
palette setters use different source-derived name accessors. Direct-palette
hardware verification does not establish PWM encoding. The Vue Pro
PWM function list explicitly excludes `IR_SCENE_LOCK`; PWM scene-lock support
remains unverified despite the independently verified standalone property.
The app's TCP capability excludes Vue Pro, so USB Ethernet is deferred. CLI,
general model capability detection, and radiometry also remain deferred.

The package contains `transport.py` (injectable GATT/Bleak), `rpc.py`
(serialization and lifecycle), `codecs.py` / `properties.py` (typed definitions
and evidence), and `camera.py` (camera API). `tests/fakes.py` models Bluetooth
without accessing the adapter. Update the reference and registry together when
new evidence changes a wire definition or capability claim.
