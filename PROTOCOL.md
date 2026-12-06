# FLIR Vue Pro BLE protocol

Wire reference for [pyvuepro](README.md), an independent Python implementation of the Vue Pro camera-control protocol. For observed test results and limitations, see [HARDWARE.md](HARDWARE.md).

## Scope and evidence

The reference target is the non-radiometric Vue Pro, part `436-0016-00`, firmware `VUE_PRO_V3.3.2`. Protocol discovery used the FLIR UAS 2 Android app 2.2.4 (`com.flir.vuepro`), whose shared definitions also cover Finch, Tyto, and radiometric variants. `Parameters.PartNumber` maps this part number to `VUE_PRO`.

Evidence terms:

| Label | Meaning |
| --- | --- |
| Verified | Observed on the reference hardware for the stated operation and values. |
| Source | Derived from the app's definitions or behavior; not necessarily hardware-tested. |
| Hypothesis | Requires investigation. |

Registry metadata distinguishes read and write evidence; action evidence is separate. Verification of one value or operation does not establish all other values, models, or physical effects. Where the registry still uses source-derived metadata for an observed read, the hardware report records the additional observation.

BLE carries camera-control RPCs. Video acquisition is independent. Neither analog nor HDMI display intensity establishes absolute temperature.

Source references below refer to JADX output of the stated app version, principally `ConnectionState.java`, `Parameters.java`, `CameraProperties.java`, `ColorPalette.java`, and `SettingSceneAdjustment.java`. Decompiled control flow can be inaccurate; prefer hardware evidence when it contradicts source assumptions. Do not incorporate proprietary application implementation code.

## GATT interface

The following UUIDs and characteristic properties were observed on hardware.

| Role | UUID | Properties |
| --- | --- | --- |
| Service | `7f955860-c6a2-5ca9-b6d2-57ca821554eb` | Primary proprietary service |
| FUNCTION_PARAM | `9f9de477-edf8-5926-aad0-605134c22deb` | Write |
| FUNCTION | `d451d7f5-60e8-5180-b0db-2678bbd5b913` | Write |
| FUNCTION_RESULT | `9562d551-6284-536b-b545-5cf0bd4026ad` | Read, Indicate |
| VALUE_CHANGED | `47ad301a-3234-51ce-ba8f-86c0c576d622` | Read, Indicate |
| UNKNOWN | `76cd5377-d146-5b87-a122-8bd4378401cf` | Read, Indicate |

The client characteristic configuration descriptor (CCCD) is `00002902-0000-1000-8000-00805f9b34fb`; `02 00` enables indications. Bleak's `start_notify()` successfully subscribes to these indication-only characteristics.

Standard Generic Access and Generic Attribute services are also present. No custom authentication handshake was needed in the Linux tests. The unknown characteristic returned an empty direct read and its CCCD returned `02 00` after subscription. No literal UUID reference was found in the app; its purpose is unknown.

## RPC wire format

Requests consist of ASCII function names and raw parameter bytes, without an apparent application-level checksum, length header, terminator, or transaction ID.

### Reading a property

1. Subscribe to `FUNCTION_RESULT` before sending requests.
2. Write ASCII `R_<PROPERTY>` to `FUNCTION` with ATT response.
3. Await a `FUNCTION_RESULT` indication containing the raw property value.

Example: `R_IR_ROI` (hex `52 5f 49 52 5f 52 4f 49`) returns `64` for ROI 100. The byte is an integer, not ASCII text.

### Writing a property or invoking an action

1. Write the encoded parameter to `FUNCTION_PARAM` with ATT response.
2. After ATT completion, write ASCII `W_<PROPERTY>` to `FUNCTION` with ATT response.
3. Await a `FUNCTION_RESULT` indication. Exactly `00` is success; other payloads are rejected by the typed library.
4. For readable properties, optionally issue a separate read and verify the value.

~~~mermaid
sequenceDiagram
    participant C as Client
    participant V as Vue Pro
    C->>V: Subscribe to result and change indications
    Note over C,V: One outstanding RPC per session
    C->>V: FUNCTION: R_IR_ROI
    V-->>C: ATT response
    V-->>C: FUNCTION_RESULT: 64
    C->>V: FUNCTION_PARAM: 32
    V-->>C: ATT response
    C->>V: FUNCTION: W_IR_ROI
    V-->>C: ATT response
    V-->>C: FUNCTION_RESULT: 00
    C->>V: FUNCTION: R_IR_ROI
    V-->>C: ATT response
    V-->>C: FUNCTION_RESULT: 32
~~~

Illustrative read followed by a verified write of ROI 50. All payloads shown as hex except function names. A result indication can arrive before the final ATT response; the library requires both to complete.

ATT response, RPC acknowledgement, semantic readback, and physical effect are distinct. A read returning `00` can be a valid value; it is not a write ACK. ROI writes demonstrate that an ACK does not guarantee the requested value was applied.

### Asynchronous events

The source indicates that `VALUE_CHANGED` carries a property name as ASCII text, and the official app schedules a new read. Keep these events separate from RPC results. Notification handlers must not initiate parallel RPCs. Actual change-event payloads have not yet been characterized on hardware.

## Session lifecycle

The app discovers services, reads the result CCCD, subscribes to result/change indications, waits about one second, then reads identity and model-specific properties. It also writes local datetime and periodically reads it. These are application behaviors, not mandatory protocol steps.

A direct Linux session worked with subscriptions, a one-second settling delay, and a property read, without clock synchronization or automatic identity reads.

### Serialization and failures

The protocol has no request ID. Use one outstanding RPC and hold the transaction lock across a parameter write, function write, and optional verification read. Prepare the result waiter before sending the request. Separate change events from replies.

pyvuepro uses the following rules:

- Timeouts, cancellation after sending, uncertain transport failures, remote disconnects, and detected unexpected/duplicate results invalidate the session. Create a new session before subsequent RPCs.
- A cancellation while waiting for the transaction lock does not invalidate the active transaction.
- Rejected ACKs, semantic readback mismatches, and typed decoding failures do not alone desynchronize the wire protocol.
- No automatic retry, reconnect, rollback, or write replay. A timed-out write may already have taken effect.
- An incorrectly delayed duplicate arriving during a subsequent request is indistinguishable from its response; payload validation cannot solve this protocol limitation.

The app uses an 1800 ms timeout and up to three attempts (source). The library defaults to 15 seconds per RPC, including GATT writes; a verification read has its own deadline. Its previous five-second deadline was insufficient for an observed Arctic palette verification.

Closing prevents further requests, wakes result waiters, waits for in-flight transport I/O, and attempts unsubscribe/disconnect. Cleanup is shielded from caller cancellation and bounded per operation; errors remain available in `cleanup_errors`. A failed setup also attempts cleanup. A closed or invalid session cannot be reopened.

Source: `ConnectionState.java` 106–111, 186–352, 626–636, 963–1202.

### Keepalive

FLIR documents a 120-second command-inactivity timeout for the Vue Pro Bluetooth radio. `ConnectionState.pingKiteIfInShowMode()` (470–479) schedules a DATETIME read every 5000 ms when visible or in Show Mode, connected, and initialized.

The library's optional `keepalive_interval` (default `None`) implements a read-only idle heartbeat using `R_DATETIME`. An enabled heartbeat starts after successful setup and waits a full interval. It:

- Uses the existing transaction lock and raw RPC path, without date parsing or clock writes.
- Updates the monotonic inactivity timestamp when ATT completion and a correlated result both occur, irrespective of semantic validation.
- Rechecks inactivity after acquiring the lock; foreground traffic postpones the heartbeat. Change events alone do not.
- Never interleaves with a verified setter or compound capture transaction.

A heartbeat failure follows normal session invalidation/cleanup. Closing or retiring the session stops the task; normal close joins it without making cleanup wait on a heartbeat that itself needs cleanup.

A five-second interval succeeded in 10- and 30-minute hardware tests. See [keepalive observations](HARDWARE.md#keepalive-and-connection-reliability) for the intermittent disconnection and measurement limits. The mechanism is connection-local; no camera-side Persistent Bluetooth command has been established.

### Diagnostics

The `pyvuepro.rpc` logger emits optional DEBUG records for functions, allowlisted setting/action payloads and replies (hex), monotonic elapsed time, and failure outcomes. Timing excludes lock wait and failure cleanup. Identity, DATETIME, and unknown/experimental values are redacted; no device address/name or backend exception message is emitted. No handlers are installed automatically.

`RpcSession.changes` contains `ChangeEvent(payload, property_name)`; names are decoded only if valid ASCII identifiers. `unknown` receives indications from the optional unidentified characteristic; `unexpected_results` retains stray RPC results. Each queue holds the 256 most recent entries, dropping the oldest on overflow. They do not signal end-of-stream.

## Property reference

Property names omit the `R_`/`W_` prefix. `u8` and `i8` are unsigned and signed one-byte integers; `u16le` and `u64le` are little-endian unsigned integers. Text values are ASCII without a NUL terminator. A Boolean is exactly one byte (`00`/`01`).

The following tables document both implemented and source-only commands. **Wire access is not necessarily typed API access.** Bounds are from the app/library unless otherwise specified; see [HARDWARE.md](HARDWARE.md) for the tested subset.

### Identity and status

| Property | Encoding | Wire access / interpretation |
| --- | --- | --- |
| PART_NUMBER | text | Read |
| SERIAL_NUMBER | text | Read |
| FW_VERSION | text | Read |
| FW_UPGRADE_VERSION | text or `00` | Read; `00` represents empty, though app validation is inconsistent |
| DATETIME | text | Read/write; app formats `yyMMddHHmmssSS` + timezone `±HHMM` (19 characters); typed API read-only |
| SD1_CARD_PRESENT | Boolean | Read |
| FREE_SD1_SPACE | u64le | Read; first eight bytes, app interprets as bytes |

The library's aggregate SD status skips the capacity read when no card is present and returns `None`; zero capacity on a present card is distinct. The two reads share a local lock but are not an atomic camera snapshot. No total capacity is implied.

Source: `Parameters.java` 1251–1268; `DashboardActivity.updateStorage()` 2240–2250 (divides capacity by 1024³ and labels it GB).

### Imaging settings

| Property | Encoding | Wire access / values |
| --- | --- | --- |
| IR_SCENE | text | R/W; see [scenes](#scenes) |
| IR_SCENE_LOCK | Boolean | R/W; see [scene lock](#scene-lock) |
| IR_COLOR_LUT | text | R/W; see [palettes](#palettes) |
| IR_ROI | u8 | R/W; typed choices 10, 25, 33, 50, 66, 75, 100 |
| TAU_DDE | i8 | R/W; −20–100 |
| TAU_ACE | i8 | R/W; −8–8 |
| TAU_SSO | u8 | R/W; 0–100 |
| TAU_BRIGHTNESS | u16le | R/W; 0–16383 |
| TAU_CONTRAST | u8 | R/W; 0–255 |
| IR_ZOOM | u16le | R/W; 100, 200, 400 (1x, 2x, 4x) |
| IR_GAIN | u8 | Read observed 2; 1 low, 2 high; typed read-only |
| FLIP_HORIZONTALLY | Boolean | R/W |
| FLIP_VERTICALLY | Boolean | R/W |
| LED_ENABLED | Boolean | R/W |

ROI's read validator allows 0–100; the app offers only the discrete typed write choices. An unsupported ROI can be acknowledged but coerced to another value. Zero did not lock AGC in the tested firmware. See [ROI experiment](HARDWARE.md#roi).

The app's gain capability check (`Parameters.IRGain.supportsDevice()`, 3414–3416) restricts gain control to radiometric Vue Pro/Tyto. Gain writes remain raw-only on this library's target.

Source: `Parameters.java` constants 19–61, validator 1163 onward, enums 1677 onward; `ConnectionState.java` setters 1770–2386 and option lists 2481 onward.

### Scenes

The Vue Pro UI lists these 14 ASCII wire names:

`Agriculture`, `Contrast`, `Default`, `Fire`, `Indoor`, `Inspection`, `Linear`, `Maritime`, `Outdoor`, `SAR`, `SeaOrSky`, `WDR`, `Custom1`, `Custom2`.

The additional `Manual` value is accepted and read back on hardware despite not appearing in the Vue Pro UI. `Manual` is not the same as scene lock or Manual FFC mode. Custom scene labels contain spaces in the UI, not on the wire.

Source: `Parameters.IRScene`, `ConnectionState.irSceneList()`, `SettingSceneAdjustment.java`.

### Palettes

The tested Vue Pro supports nine palette names, identical for reads and writes.

| Python enum member | ASCII wire name |
| --- | --- |
| WHITE_HOT | WhiteHot |
| BLACK_HOT | BlackHot |
| GREEN_HOT | GreenHot |
| FUSION | Fusion |
| IRONBOW | Ironbow |
| LAVA | Lava |
| ARCTIC | Arctic |
| GREY_RED | GreyRed |
| INST_ALERT | InstAlert |

The app uses `getFwName()` for direct writes and `getName()` for reads, with a source-derived `Ironbow1` write alias. On tested firmware `Ironbow1` is rejected and `Ironbow` works. The library uses the verified wire name and retains generic codec alias support for potential other targets.

Source: `Parameters.IRColorLut`, `ColorPalette.java`, `ConnectionState.irColorLutList()` and `selectIRColorLut()`.

### Scene lock

`IR_SCENE_LOCK` is a standalone Boolean property, with verified reads and writes of `00` and `01` and successful ACK `00`. Enabling it preserves scene and ROI; it is not a special ROI value. It prevented visible automatic intensity rescaling and suppressed periodic FFC under the tested conditions.

| Operation | Observed effect on lock |
| --- | --- |
| Write IR_ROI (same or different value) | Releases |
| IR_SCENE: Linear → Outdoor | Releases |
| IR_SCENE: Linear → Linear | Preserves |
| IR_COLOR_LUT | Preserves |
| TAU_BRIGHTNESS, TAU_CONTRAST | Preserve |
| TAU_DDE, TAU_ACE, TAU_SSO | Preserve |
| IR_ZOOM, both flips | Preserve |
| IR_DO_FFC | Preserves |

These are observed interactions, not an exhaustive state machine. Brightness and contrast writes while locked read back correctly but produced no apparent visual change in Linear. Subsequent Manual-mode tests showed visible effects; see [hardware observations](HARDWARE.md#manual-imaging-scene). The exact transfer function remains quantitatively unverified.

The library sends same-value writes, does not automatically query the lock after other setters, and does not restore it implicitly. Scene lock is never automatically changed on connect or close. Apply scene and ROI before enabling it.

The app's PWM function enum includes `IR_SCENE_LOCK`, but its Vue Pro/Vue Pro RAD PWM lists exclude it. This does not contradict the verified standalone property and does not establish PWM assignment support.

### Capture and output settings

| Property | Encoding | Wire access / values |
| --- | --- | --- |
| RECORD_STATUS | u8 | R/W; 0 stopped, 1 started (2 is INVALID) |
| RECORD_MODE | text | R/W; PERIODIC_STILL, TIMELAPSE, REALTIME_VIDEO; may reboot |
| IR_VIDEO_FILE_TYPE | text | R/W; MJPEG, H264, TIFF; may reboot |
| STILL_FILE_TYPE | text | R/W; JPEG, FFF, TIFF |
| ANALOG_VIDEO_TYPE | text | R/W; NTSC, PAL; may interrupt video |
| STILL_PERIOD | u8 | R/W; 0–60 seconds, 0 selects Single |
| TIMELAPSE_PERIOD | u8 | R/W; 1–60 seconds |
| PLAYBACK_FRAMERATE | u8 | R/W; 1–60 frames/s |
| RECORD_STATE_TONE | Boolean | R/W |
| SNAPSHOT_TONE | Boolean | R/W |

These definitions are derived from the app's Vue Pro branch, which restricts the shared recording/file-type enums. Typed configuration writes and actual recording remain unvalidated on the reference camera. FFF selection alone does not establish radiometric support.

#### Capture mode mapping

| UI / CaptureMode | RECORD_MODE | STILL_PERIOD |
| --- | --- | --- |
| Single / SINGLE | PERIODIC_STILL | 0 |
| Multiple / MULTIPLE | PERIODIC_STILL | 1–60 seconds (default 1) |
| Time Lapse / TIMELAPSE | TIMELAPSE | Unchanged |
| Video / VIDEO | REALTIME_VIDEO | Unchanged |

The source represents Single and Multiple using the same wire mode. The app's settings fragment writes mode before period; its dashboard writes period before mode for Multiple.

pyvuepro checks STOPPED, reads the current wire mode, writes/verifies the required still period, and changes RECORD_MODE only if necessary. The period comes first to avoid losing the session on a potentially rebooting mode change. This is library policy, not a hardware-verified ordering requirement. Time Lapse and Video preserve the other timing parameters. The local lock covers the sequence; a failure can leave earlier writes applied.

The app disables photo/video format, mode, period, and playback-framerate editors while recording. The typed library mirrors this guard by reading RECORD_STATUS and raising `RecordingInProgress`. Recording and snapshot tones remain independent. Analog output selection may interrupt the video signal; the app also queues FFC, which the library leaves as an explicit action.

Start/stop send explicit `01`/`00` via RECORD_STATUS, not a toggle. The app uses the same control for Single capture. Single capture may have already returned to STOPPED at verification; the library reports a mismatch instead of repeating capture. ACK-only control is available and does not prove file creation.

Source: `ConnectionState.recordingModeList()` 2559–2566, `selectAnalogVideoType()` 1847–1852; `SettingsCaptureFragment.java` 185–261, 598–602, 1017–1037; `DashboardActivity.java` 197, 1257–1260, 1294–1303, 2487–2513, 2530–2549; `resources/res/values/arrays.xml` 251–256; `resources/res/layout/content_dashboard.xml` around 1433, 1503, 1569.

#### Reboot-prone configuration

RECORD_MODE and IR_VIDEO_FILE_TYPE have an app reboot-confirmation path (`ConnectionState.showDisconnectConfirmationDialog()`, 1205–1233) and distinct timeout handling (268–284). Exact conditions and timing remain unverified.

The default `RebootPolicy.VERIFY` requires normal ACK and semantic readback. `RECONNECT_AFTER_ACK` requires ATT completion plus exactly `00`, then retires the session, skips verification, and returns `reconnect_required=True`. This is not timeout-as-success. A fresh session must read back the setting; writes are not replayed. The generic typed `write(..., verify=False)` applies the same retirement policy to properties marked `may_reboot`; raw RPCs do not.

### Actions

Actions use `W_<NAME>` and the indicated parameter. Do not assume an action has a corresponding readable property.

| Action | Argument (hex) | Evidence / availability |
| --- | --- | --- |
| IR_DO_FFC | `01` | Verified ACK and shutter activation in Linear and Manual; typed |
| SAVE_CUSTOM_SCENE | `01` or `02` | Source; overwrites slot, typed |
| RECORD_SNAPSHOT | `01` | Source; app capability restricts to Tyto, not typed for Vue Pro |
| DISABLE_BLUETOOTH | `01` | Source; can disconnect access; not typed |
| FACTORY_RESET | `01` | Source; destructive; not typed |
| UPGRADE_FW | `01` | Source; firmware operation; not typed |

`perform_ffc()` and `save_custom_scene(slot)` return `ActionResult` with ACK and evidence, not physical completion or persistence. FFC does not implicitly change scenes. Saving does not select the slot. Avoid blind probing of destructive commands.

Source: `ConnectionState.java` 1948–1960, 2037–2081; `Parameters.java` 247–253.

## Deferred capability areas

These definitions are retained for protocol exploration, not as a promise that they are supported by the tested firmware or exposed in the typed API.

### PWM and serial

| Property | Encoding / source choices |
| --- | --- |
| NUM_PWM_{1..4}_STATES | u8; 2 or 3 |
| PWM_{1..4}_STATE | u8; 1, 2, 3 |
| PWM_{1..4}_FUNCTION | text |
| PWM_LUT_STATE_{1..3} | Palette text |
| PWM_ROI_STATE_{1..3} | ROI mapping |
| PWM_SCENE_STATE_{1..3} | Scene text |
| PWM_REC_MODE_STATE_{1..3} | Recording mode mapping |
| USB_PWM12_VP | Boolean; link PWM channels 1/2 to USB connector |
| SERIAL_PROTOCOL | text; PWM, MAVLINK (CANBUS in shared enum) |
| SERIAL_DATA_RATE | text; 57600, 115200, 230400 |
| BT_TX_POWER | u8; 1–100 |

Mapping properties are indexed by state, not channel, and appear global per function. The source's PWM palette setter uses `getName()` rather than `getFwName()`; direct palette tests do not establish PWM encoding. Serial mode changes also adjust conflicting PWM assignments in the app. Typed configuration is deferred until those interactions are understood.

The Vue Pro PWM function list contains IR_COLOR_LUT, IR_SCENE, RECORD_STATUS, RECORD_SNAPSHOT, IR_ZOOM, IR_DO_FFC, IR_ROI, RECORD_MODE, and DISABLED. The shared enum also defines IR_SCENE_LOCK and SYNC_SIGNAL, but the Vue Pro list excludes them; PWM assignments remain unverified.

Source: `Parameters.java` 149 onward, `PWMFunction` 2498 and 2546–2550; `ConnectionState.java` 1798–1802, 2069–2073, 2136–2153.

### USB networking

`USB_INTERFACE` is a shared text enum (MASS_STORAGE, ETHERNET). `Parameters.TCPSupported()` (191–193) allows Finch and Tyto but excludes Vue Pro. No Vue Pro USB Ethernet or TCP support is established.

### Radiometry

Source definitions include RAD_EMISSIVITY, RAD_AIR_TEMP, TARGET_RANGE, RAD_HUMIDITY, RAD_SKY_COND, TEMPERATURE_UNIT, SPOT_METER, SCENE_METER, RAD_APPLICATION, RAD_OT_ALT, RAD_OT_STL, RAD_OT_ALT_THRESH, RAD_OT_STL_THRESH, and radiometry source selectors. Model support, units, scaling and bounds require separate review before typed support.

Source: `CameraProperties.java` 9–20, 22–113 (model/radiometric property lists); `Parameters.validate()`; `ConnectionState.java` 2153–2308.

## Minimal transport example

This is a diagnostic example, not a substitute for the reusable serialized RPC session. Supply an address obtained through scanning (see [README](README.md#quick-start)).

~~~python
import asyncio
import sys

from bleak import BleakClient

FUNCTION = "d451d7f5-60e8-5180-b0db-2678bbd5b913"
RESULT = "9562d551-6284-536b-b545-5cf0bd4026ad"
CHANGED = "47ad301a-3234-51ce-ba8f-86c0c576d622"


async def main(address):
    async with BleakClient(address) as client:
        queue = asyncio.Queue()
        await client.start_notify(
            RESULT, lambda _, data: queue.put_nowait(bytes(data))
        )
        await client.start_notify(
            CHANGED, lambda _, data: print("Changed:", bytes(data))
        )
        await asyncio.sleep(1)
        await client.write_gatt_char(FUNCTION, b"R_IR_ROI", response=True)
        result = await asyncio.wait_for(queue.get(), 15)
        print(result.hex(" "))


asyncio.run(main(sys.argv[1]))
~~~

The example disconnects on failure and issues only one RPC. Repeated or concurrent requests require the lifecycle and correlation rules above.
