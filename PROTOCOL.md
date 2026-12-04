# FLIR Vue Pro BLE protocol

Reverse-engineering notes and implementation handoff | 2026-12-03

## 1. Scope and evidence

Goal: build an independent Linux/Python client for the FLIR Vue Pro camera using Bleak/BlueZ, with particular emphasis on stable thermal video for computer vision. The owner has a working HDMI capture setup. The BLE interface controls camera settings; it has not been shown to carry video.

Evidence labels used below:

- **Verified:** observed on the owner's physical camera.
- **Source:** derived from the decompiled Android application, not necessarily hardware-tested.
- **Hypothesis:** requires further investigation.

Camera tested in the original experiments: advertised name `VP269010`, address `00:1E:C0:2F:B6:01`. The implementation target is **Vue Pro firmware `VUE_PRO_V3.3.2`, part number `436-0016-00`**, using the official **FLIR UAS 2 Android application 2.2.4** as the feature reference. `Parameters.PartNumber` maps this part number to non-radiometric `VUE_PRO` (lines 3278–3279). The owner reports the palette and subsequent property hardware tests below on this part/firmware; target identity alone does not verify other features. The implementation has not queried the physical camera during development. Do not assume every camera/firmware behaves identically. The Android package is `com.flir.vuepro`; `ConnectionState.java` refers to app version 2.2.4. The app covers Vue Pro, Finch, and Tyto families, including radiometric variants.

Primary evidence: decompiled `ConnectionState.java`, `Parameters.java`, `CameraProperties.java`, `ColorPalette.java`, `SettingSceneAdjustment.java`; ROI options from `resources/res/values/arrays.xml`; hardware test results in the ChatGPT conversation. Line numbers below refer to the supplied JADX output. Do not copy application code wholesale; implement the observed protocol independently. Decompiled Java can contain incorrect control-flow reconstruction.

## 2. GATT interface (verified)

| Role | UUID | Properties |
| --- | --- | --- |
| Service | `7f955860-c6a2-5ca9-b6d2-57ca821554eb` | Primary proprietary service |
| FUNCTION_PARAM | `9f9de477-edf8-5926-aad0-605134c22deb` | Write |
| FUNCTION | `d451d7f5-60e8-5180-b0db-2678bbd5b913` | Write |
| FUNCTION_RESULT | `9562d551-6284-536b-b545-5cf0bd4026ad` | Read, Indicate |
| VALUE_CHANGED | `47ad301a-3234-51ce-ba8f-86c0c576d622` | Read, Indicate |
| UNKNOWN | `76cd5377-d146-5b87-a122-8bd4378401cf` | Read, Indicate |

CCCD UUID: `00002902-0000-1000-8000-00805f9b34fb`. Indications use `02 00`. Bleak `start_notify()` successfully subscribes to these indication-only characteristics. The unknown characteristic read returned zero bytes; its CCCD read returned `02 00` after subscription. No literal UUID reference was found in the decompiled APK. Its purpose is unknown; make subscription optional for diagnostic use.

Standard Generic Access and Generic Attribute services are also present. No custom authentication handshake was needed for the successful Linux test; do not infer that all firmware has no access controls.

## 3. RPC wire protocol

The protocol uses ASCII function names and raw parameter bytes. No application-level checksum, length header, terminator or transaction ID is apparent in the recovered transport.

### Read (verified)

1. Subscribe to `FUNCTION_RESULT` before sending any requests.
2. Write ASCII `R_<PROPERTY>` to `FUNCTION` using a write with response.
3. Await a `FUNCTION_RESULT` indication. Its payload is the property value, not an ACK wrapper.

Example: write `R_IR_ROI` (hex `52 5f 49 52 5f 52 4f 49`); result `64` means ROI 100, not the ASCII string `d`.

### Write (verified)

1. Write raw argument bytes to `FUNCTION_PARAM` with response.
2. After GATT completion, write ASCII `W_<PROPERTY>` to `FUNCTION` with response.
3. Await a `FUNCTION_RESULT` indication. Exactly `00` is treated by the Android application as success; other payloads indicate failure for a write.
4. Optionally read the property back and compare semantic values. **ACK success does not guarantee the requested value was applied.** ROI experiments demonstrate this directly.

Do not interpret a one-byte zero response to a read as failure or as a write ACK. It can be a valid property value.

### Asynchronous events (source)

`VALUE_CHANGED` carries a property name as text. The official app queues a new read of that property. Keep events separate from RPC results. Do not launch a parallel RPC from an indication callback; enqueue work for later. No actual change-event payload was supplied in the hardware logs yet.

### Initialization and lifecycle

Official app: discover services; read result CCCD; enable indications on result then change channel; after about 1 second read part number, firmware version and upgrade version; query model-specific properties. It also writes local datetime and periodically reads datetime (5 s while visible/show mode). These are app behaviors, not proven protocol requirements. Our direct Linux test succeeded with subscriptions, a 1-second delay and `R_IR_ROI`, without clock synchronization or identity reads. Do not silently change the camera clock.

**Documentation/source evidence, not hardware-verified here:** FLIR documents that Vue Pro disables its Bluetooth radio after 120 seconds of command inactivity (documentation finding supplied by the owner). `ConnectionState.pingKiteIfInShowMode()` at 470–479 queues a DATETIME read every 5000 milliseconds only when visible or in Show Mode, connected, and initial properties have been read. This supports a connection-level read-only heartbeat; it does not establish a camera-side Persistent Bluetooth property.

pyvuepro offers optional `keepalive_interval: float | None = None` in `VuePro.connect()`, the injected-transport constructor, and `RpcSession`. `None` creates no keepalive task. An enabled task starts only after session setup/subscriptions/settling, waits a full interval in seconds, and uses `R_DATETIME` through the existing transaction lock and RPC engine. The reply remains raw; no clock write or date parsing is required for heartbeat traffic. A completed ATT write plus correlated RPC result updates the monotonic inactivity timestamp, independently of semantic decode/application checks. Asynchronous change events and incomplete/failed wire exchanges do not update it. The task checks inactivity again under the lock to suppress redundant reads after foreground traffic; it never splits a setter/readback pair or compound transaction.

Closing or invalidating a session cancels its keepalive; normal close joins it after independently shielded transport cleanup. A heartbeat's own timeout/transport failure invalidates and disconnects exactly as a foreground RPC would. Its error remains in `invalid_reason`; there is no automatic retry, reconnect, or write replay. Cleanup must not join a heartbeat that is itself waiting for cleanup, which would deadlock. Unit tests use controlled monotonic time and mocked transport; no new hardware evidence is claimed. An interval with margin below 120 seconds is appropriate for experiments, but scheduler stalls/long transactions can still delay traffic. Keepalive is only for the current connection: **the camera may still disable its radio after disconnecting**. No Persistent Bluetooth property or persistence API is implemented.

### Concurrency and error handling

One outstanding RPC per camera, including both writes for a setter. Use an `asyncio.Lock` covering the entire transaction and optional verification. The result payload has no visible correlation ID. Register the pending future before the first write so fast indications are not lost. Treat unexpected results as a protocol synchronization issue; do not silently reuse stale responses. On timeout, cancellation after sending, or uncertain transport failure, invalidate the connection and reconnect before issuing further RPCs. Avoid automatic retries for non-idempotent operations (FFC, recording, saving, reset). Official app uses 1800 ms timeout and up to 3 attempts. The initial Linux tests used a configurable 5-second RPC timeout, but a later Arctic verification read exceeded that deadline despite the write applying. **pyvuepro now defaults to 15 seconds per RPC**, including ATT writes; the verification read has its own deadline. The timeout remains configurable, and all fail-closed rules remain in force. Distinguish ATT write success, RPC ACK, and verified property application. Never automatically replay a write after reconnecting.

Optional standard Python DEBUG logging is available on `pyvuepro.rpc`. It logs function names, known setting/action payloads and responses as hex, monotonic elapsed times for each wire exchange, and failure outcomes. It installs no handlers and does not enable itself. Timing excludes queue wait and failure cleanup; wire responses do not imply verified property application. Identity, DATETIME/timezone, and unknown/experimental payloads are redacted even at DEBUG. Device names/addresses and backend exception messages are not logged. This diagnostic facility does not issue extra RPCs or alter timeout/retry policy.

Source: `ConnectionState.java` 106–111, 186–352, 963–1044, 1047–1202, 470–479, 626–636.

`RECORD_MODE` and `IR_VIDEO_FILE_TYPE` are treated as potentially rebooting configuration writes. The app contains a reboot-confirmation path for these properties (`showDisconnectConfirmationDialog()`, 1205–1233), and distinguishes them from ordinary properties in write-timeout handling (268–284). Exact reboot conditions and timing on VUE_PRO_V3.3.2 remain unverified; a disconnect is not evidence of success. pyvuepro defaults to strict ACK plus readback. Its explicit `RebootPolicy.RECONNECT_AFTER_ACK` instead requires normal ATT completion and exactly `00`, then invalidates/disconnects the session without readback. The result is acknowledged but **unverified**, with `reconnect_required=True`. A fresh connection and explicit readback are needed. A timeout, cancellation, or disconnect during the transaction still raises an error; the policy never treats missing ACKs as success or replays a write.

## 4. Most important discovery: Manual AGC

**Verified:** `IR_SCENE` accepts `Manual` even though the Vue Pro Android UI does not list it. The camera acknowledges and reads it back as ASCII `Manual`. Independent brightness and contrast writes work. The owner observed no apparent automatic rescaling when moving a hand into the image, and no audible FFC shutter during the test; shutter sounded after restoring the settings. This is preliminary qualitative evidence, not proof of fixed gain/offset or disabled automatic FFC.

Working sequence (existing `write_property(name, bytes)` helper):

```python
await write_property("IR_SCENE", b"Manual")
assert await read_property("IR_SCENE") == b"Manual"
await write_property("TAU_BRIGHTNESS", bytes.fromhex("00 20"))  # 8192, uint16 LE
await write_property("TAU_CONTRAST", bytes.fromhex("40"))       # 64, uint8
```

Readbacks: brightness `00 20`, contrast `40`. No ROI manipulation was necessary to enter Manual. The prior observed Linear settings were ROI 10, DDE 0, ACE 3, SSO 7, brightness 8192, contrast 32, IR_GAIN 2. Restore the actual pre-test settings rather than hardcoding these values for other users. Restore scene first, then any affected parameters, and verify; scene changes may alter other settings. If a timeout occurs, reconnect before restoration.

For CV, a stable transfer function is desirable: `output = clip(a * sensor_signal + b, 0, 255)`. The exact mapping, clipping, quantization, sensor drift, and gain-switching behavior are unknown. HDMI video is not equivalent to raw radiometric data. Do not promise absolute temperature measurement or safety-critical detection performance.

### Scene locking (standalone property, hardware-verified)

**Verified by the owner on Vue Pro part 436-0016-00, firmware VUE_PRO_V3.3.2:** `IR_SCENE_LOCK` is a readable/writable standalone property. This supersedes the earlier experimental status of the standalone RPC; the Android app's PWM filtering is separate evidence and does not determine RPC support.

| Operation | Wire value / result |
| --- | --- |
| `R_IR_SCENE_LOCK` | Exactly one Boolean byte: `00` unlocked, `01` locked |
| `W_IR_SCENE_LOCK` parameter | `00` unlocks, `01` locks |
| Successful write ACK | Exactly `00` |
| Readback | Both unlocked and locked values verified |

Locking preserved the selected `IR_SCENE` and `IR_ROI` values. **Scene locking suppressed automatic FFC for approximately 60 minutes under the tested conditions: Linear scene, ROI 100, lock enabled.** Under previously observed unlocked conditions automatic FFC occurred at approximately 240-second intervals. Unlocking immediately produced an audible physical shutter activation. These observations do not establish indefinite suppression or calibration completion timing.

**Additional hardware characterization on the same target:** enabling scene lock visually prevented automatic intensity rescaling as the thermal scene changed. This establishes qualitative suppression of automatic intensity rescaling under the tested conditions; the quantitative transfer function and fixed sensor gain/offset remain uncharacterized.

Writing `IR_ROI` implicitly disables `IR_SCENE_LOCK`, **including writes of the existing ROI value**. This is a native firmware side effect, distinct from enabling the lock preserving the existing scene and ROI. pyvuepro preserves the side effect: ROI verification checks ROI only, with no automatic lock read or re-enable command. Same-value writes are transmitted, not optimized away. Call `get_scene_lock()` explicitly to inspect the resulting state if needed.

**Completed setter interaction validation on Vue Pro VUE_PRO_V3.3.2:** the owner reports that all 12 tests succeeded with verified property readback. The following lock effects were observed under the reported test conditions:

| Operation | Observed scene-lock effect |
| --- | --- |
| IR_ROI, including writes of the existing value | Releases lock |
| IR_SCENE: Linear → Outdoor | Releases lock |
| IR_SCENE: reapply Linear | Preserves lock |
| TAU_BRIGHTNESS | Preserves lock |
| TAU_CONTRAST | Preserves lock |
| TAU_DDE | Preserves lock |
| TAU_ACE | Preserves lock |
| TAU_SSO | Preserves lock |
| IR_ZOOM (digital zoom) | Preserves lock |
| FLIP_HORIZONTALLY | Preserves lock |
| FLIP_VERTICALLY | Preserves lock |

Previous validation also established that palette changes (`IR_COLOR_LUT`) and explicit `IR_DO_FFC` commands preserve scene lock. These results do not characterize every possible value, scene transition, or firmware version. **Changing scenes can release the lock:** Linear → Outdoor is verified; preservation when reapplying Linear must not be generalized to other scene writes.

Explicit `IR_DO_FFC` while locked returned ACK `00`, and subsequent `R_IR_SCENE_LOCK` confirmed that the lock remained enabled. This verifies command acknowledgement and lock retention, not physical calibration completion. No audible-shutter or calibration-duration observation is inferred for this additional locked test.

**Recommended order:** configure the desired scene, ROI, and other imaging parameters first, then enable scene lock. For subsequent changes, use the observed interactions above and explicitly inspect lock state when needed. Untested setters and other scene transitions remain uncharacterized. Temperature-triggered FFC behavior, quantitative AGC behavior across conditions, and persistence across power cycles also remain to be independently characterized.

pyvuepro exposes `get_scene_lock() -> bool` and `set_scene_lock(enabled: bool, *, verify: bool = True) -> WriteResult[bool]` using the existing Boolean codec, serialized RPC engine, and default semantic readback verification. `verify=False` explicitly requests ACK-only control. The library does not change scene or ROI when setting the lock, never enables or disables scene locking automatically on connection or close, and never restores it after ROI or scene writes. Scene and imaging setters transmit same-value writes and preserve native firmware semantics. `perform_ffc()` returns its ACK without automatically querying lock state. This update changes documentation/evidence notes only; no operational or codec changes or hardware commands were needed.

## 5. ROI experiment (verified)

UI choices: 10, 25, 33, 50, 66, 75, 100. Read validator accepts 0–100. UI specifically handles zero but does not offer it as a choice.

| Requested | Actual readback | ACK |
| ---: | ---: | --- |
| 100 | 100 | `00` |
| 50 | 50 | `00` |
| 42 | 100 | `00` |
| 25 | 25 | `00` |
| 10 | 10 | `00` |
| 5 | 100 | `00` |
| 0 | 10 | `00` |

Immediate and delayed readbacks agreed in the first test. Repeated experiment explicitly selected Linear; original scene was already Linear. Scene stayed Linear after every ROI write. Zero is not a verified lock mechanism; it could have special internal behavior, but do not expose it as `lock_agc()`. Typed setter should accept the seven UI choices; raw access can support controlled experimentation. Not every UI choice has been hardware-tested.

## 6. Property registry

Names below omit the `R_`/`W_` prefix. `u8`, `i8`, `u16le`, `u64le` mean unsigned/signed integer wire encodings; strings are ASCII literals for known values, no NUL suffix. Validate lengths before decoding. These are source-derived unless marked verified. Read validation bounds and UI choices are not guarantees of firmware acceptance.

| Property | Encoding | Access / values / notes |
| --- | --- | --- |
| PART_NUMBER | text | Read identity |
| SERIAL_NUMBER | text | Read identity |
| FW_VERSION | text | Read firmware |
| FW_UPGRADE_VERSION | text or `00` | Read; app interprets zero as empty, although its validator rejects empty |
| DATETIME | text | Read/write; app generates `yyMMddHHmmssSS` + timezone `±HHMM` (19 chars), two fractional-second digits; opt-in clock write only |
| SD1_CARD_PRESENT | u8 | Read, 0/1 |
| FREE_SD1_SPACE | u64le | Read; first 8 bytes. App treats as bytes and divides by 1024³ for its GB label; units not independently hardware-verified |
| IR_SCENE | text | Read/write; see scene list; Manual verified; on VUE_PRO_V3.3.2, Linear → Outdoor releases scene lock, reapplying Linear preserves it; other transitions uncharacterized |
| IR_SCENE_LOCK | u8 Boolean | Read/write False/True (`00`/`01`) and ACK `00` hardware-verified on 436-0016-00 / VUE_PRO_V3.3.2; prevents automatic intensity rescaling and suppresses automatic FFC under tested conditions; ROI writes (including same-value) and Linear → Outdoor clear it; tested preserving operations are listed in section 4 |
| IR_COLOR_LUT | text | All nine Vue Pro palette values read/write hardware-verified on 436-0016-00 / VUE_PRO_V3.3.2; mapping below |
| IR_ROI | u8 | Read/write verified; discrete values above; writing ROI, even its existing value, implicitly disables IR_SCENE_LOCK on the tested target; writes are not skipped and client does not re-lock |
| TAU_DDE | i8 | Read/write range -20..100; -20, 0, 25, 50, 100 hardware-verified with semantic readback/restoration on 436-0016-00 / VUE_PRO_V3.3.2 |
| TAU_ACE | i8 | Read/write range -8..8; -8, -4, 0, 4, 8 hardware-verified with semantic readback/restoration on the target; earlier read 3 also verified; image effects require characterization |
| TAU_SSO | u8 | Read/write range 0..100; 0, 25, 50, 75, 100 hardware-verified with semantic readback/restoration on the target; earlier read 7 also verified; image effects require characterization |
| TAU_BRIGHTNESS | u16le | Read/write verified, 0..16383 |
| TAU_CONTRAST | u8 | Read/write verified, 0..255 |
| IR_ZOOM | u16le | Read/write 100, 200, 400 = 1x, 2x, 4x hardware-verified with semantic readback/restoration and visual confirmation on the target |
| IR_GAIN | u8 | Read/write; 1 low, 2 high; app declares support for Vue Pro RAD/Tyto RAD, observed read 2 on test unit |
| FLIP_HORIZONTALLY | u8 | Read/write False/True (0/1) hardware-verified with semantic readback/restoration and visual orientation confirmation on the target |
| FLIP_VERTICALLY | u8 | Read/write False/True (0/1) hardware-verified with semantic readback/restoration and visual orientation confirmation on the target |
| LED_ENABLED | u8 | Read/write 0/1; toggle successfully tested |
| RECORD_STATUS | u8 | Read/write 0 stopped, 1 started; app enum value 2 is INVALID, excluded from typed commands |
| RECORD_MODE | text | Read/write; Vue Pro UI: PERIODIC_STILL, TIMELAPSE, REALTIME_VIDEO; change may reboot |
| IR_VIDEO_FILE_TYPE | text | Read/write; Vue Pro UI: MJPEG, H264, TIFF; change may reboot |
| STILL_FILE_TYPE | text | Read/write; Vue Pro UI: JPEG, FFF, TIFF |
| ANALOG_VIDEO_TYPE | text | Read/write NTSC/PAL; may disrupt HDMI capture |
| STILL_PERIOD | u8 | Read/write 0..60; 0 selects Single in PERIODIC_STILL, 1..60 seconds selects Multiple |
| TIMELAPSE_PERIOD | u8 | Read/write 1..60 seconds; Vue Pro capability |
| PLAYBACK_FRAMERATE | u8 | Read/write 1..60 frames/s; Vue Pro capability |
| RECORD_STATE_TONE | u8 | Read/write 0/1 |
| SNAPSHOT_TONE | u8 | Read/write 0/1 |
| BT_TX_POWER | u8 | Read/write 1..100; avoid casual changes |
| SERIAL_PROTOCOL | text | Read/write; UI offers PWM and MAVLINK; CANBUS exists in shared enum, not offered |
| SERIAL_DATA_RATE | text | Read/write 57600, 115200, 230400 |
| USB_INTERFACE | text | Shared source enum MASS_STORAGE, ETHERNET; TCP capability excludes Vue Pro, so typed Ethernet support is deferred |

Source: `Parameters.java` constants 19–61, validator 1163 onward, enums 1677 onward; `ConnectionState.java` setters 1770–2386 and option lists 2481 onward. In particular `recordingModeList()` and `irVideoFileTypeList()` restrict shared enums by camera family. Serial mode changes in the official app also adjust conflicting PWM assignments; defer typed setter until these interactions are implemented.

### Zoom, image adjustments, and orientation (hardware-verified)

The owner reports **22 successful setter tests** on Vue Pro part **436-0016-00**, firmware **VUE_PRO_V3.3.2**. Every test passed semantic readback and restoration of the original value:

| Property | Tested values |
| --- | --- |
| IR_ZOOM | 100, 200, 400 |
| TAU_DDE | -20, 0, 25, 50, 100 |
| TAU_ACE | -8, -4, 0, 4, 8 |
| TAU_SSO | 0, 25, 50, 75, 100 |
| FLIP_HORIZONTALLY | True, False |
| FLIP_VERTICALLY | True, False |

Visual inspection confirmed zoom and image orientation changes. ACE and SSO produced no apparent visual changes in Linear mode during these tests. Their writes and readbacks are verified; this does not establish their image-processing effects across scenes or that they are ineffective in general. Image-processing effects remain scene-dependent and require further characterization; this report does not establish a visual DDE effect. Write acceptance at untested intermediate parameter values and on other models/firmware remains unverified, even when within source-derived validation bounds; the earlier verified ACE=3 and SSO=7 reads remain valid read-only evidence.

Measured **write-plus-verification latency was 1.295–3.366 seconds**, with many measurements clustering around **2.767 seconds**. These are combined setter/readback measurements, not per-RPC times or a guaranteed response-time bound. They do not identify the cause of the timing pattern or change the configurable 15-second RPC deadline and fail-closed policy. No codec or operational change was needed for this evidence update, and no hardware command was issued during the documentation update.

### Palettes (Vue Pro: all nine hardware-verified)

All nine values below are hardware-verified for reading and writing on Vue Pro part **436-0016-00**, firmware **VUE_PRO_V3.3.2**. In the owner's complete palette test every setter returned success, the requested value was read back correctly, and visual inspection confirmed each change. These results do not establish encoding support on other camera families or firmware.

| Semantic/read name | Write ASCII | Evidence for reading and writing |
| --- | --- | --- |
| WhiteHot | WhiteHot | Verified |
| BlackHot | BlackHot | Verified |
| GreenHot | GreenHot | Verified |
| Fusion | Fusion | Verified |
| Ironbow | Ironbow | Verified |
| Lava | Lava | Verified |
| Arctic | Arctic | Verified |
| GreyRed | GreyRed | Verified |
| InstAlert | InstAlert | Verified |

**Hardware correction reported by the owner:** `W_IR_COLOR_LUT` with ASCII `Ironbow1` returns `FF` (rejected) on this target. The same write with ASCII `Ironbow` returns `00`; subsequent `R_IR_COLOR_LUT` returns ASCII `Ironbow`. Physical HDMI output confirms Ironbow was applied. WhiteHot and BlackHot are also hardware-verified for reading and writing.

**Verification latency observed by the owner:** an earlier Arctic selection applied at the camera but timed out during `R_IR_COLOR_LUT` verification with the former five-second RPC deadline. Reconnection confirmed Arctic was applied. A subsequent complete nine-palette test succeeded, including Arctic. This is evidence that a verification timeout can follow an applied write, not evidence that a timed-out transaction is safe to reuse. The implementation now defaults to 15 seconds per RPC while retaining invalidation, mandatory reconnection after ambiguity, and no automatic write replay. No claim is made that 15 seconds guarantees every response will arrive.

The earlier source-derived `Ironbow` → `Ironbow1` write alias is therefore removed from pyvuepro's Vue Pro palette property. The decompiled app uses `getFwName()` on write and `getName()` on read and defines the `Ironbow1` write name. That source evidence is retained as a discrepancy, not the wire reference for this tested target. The owner also reports that selecting Ironbow in the official Android app fails to change the palette; this is consistent with the rejected alias, but does not constitute a captured trace of the app's BLE writes.

Generic `EnumCodec` write-alias support remains available for future model-specific use. **Do not infer that `Ironbow1` is invalid on other camera families or firmware versions.** Other palettes exist in the shared enum but are not exposed for Vue Pro. Source references for the original mappings: `Parameters.IRColorLut`, `ColorPalette.java`, `ConnectionState.irColorLutList()` and `selectIRColorLut()`.

### Scenes (Vue Pro UI, source)

Wire names: `Agriculture`, `Contrast`, `Default`, `Fire`, `Indoor`, `Inspection`, `Linear`, `Maritime`, `Outdoor`, `SAR`, `SeaOrSky`, `WDR`, `Custom1`, `Custom2`. Additional hidden `Manual` is hardware-verified. Custom display labels contain spaces, wire names do not. Source: `Parameters.IRScene`, `ConnectionState.irSceneList()`, `SettingSceneAdjustment.java`.

### Actions (verified and source-derived)

| Function | Argument | Evidence / notes |
| --- | --- | --- |
| IR_DO_FFC | `01` | Verified on Vue Pro VUE_PRO_V3.3.2 in Linear and Manual: ACK `00` and audible physical shutter activation; ACK does not confirm calibration completion |
| SAVE_CUSTOM_SCENE | `01` or `02` | Source: overwrites custom slot; explicit user request only; not hardware-verified |
| RECORD_SNAPSHOT | `01` | Source: app support check restricts to Tyto; do not assume Vue Pro |
| DISABLE_BLUETOOTH | `01` | Source: can disconnect access; omit from normal CLI |
| FACTORY_RESET | `01` | Source: destructive; omit from normal CLI |
| UPGRADE_FW | `01` | Source: firmware operation; omit from normal CLI |

Source: `ConnectionState.java` 1948–1960, 2037–2081; `Parameters.java` 247–253. No blind probing of destructive commands.

pyvuepro exposes `perform_ffc()` as a hardware-verified explicit action on the firmware/scenes below; `save_custom_scene(1 or 2)` remains source-derived. They send `W_IR_DO_FFC` / `W_SAVE_CUSTOM_SCENE`, require exactly `00`, and do not invent `R_` counterparts. An ACK does not prove physical calibration completion, persistence of a saved scene, or suppression of automatic FFC. Saving overwrites the selected slot; it does not select that scene. FFC never implicitly changes Manual or any other scene.

**Explicit FFC hardware validation reported by the owner, Vue Pro firmware VUE_PRO_V3.3.2:** three commands were executed in Linear mode and three in Manual mode. All six returned ACK `00` and produced audible physical shutter activations. Explicit FFC therefore works in both tested scenes.

| Scene | RPC completion latency, trial 1 (s) | Trial 2 (s) | Trial 3 (s) |
| --- | ---: | ---: | ---: |
| Linear | 0.426 | 0.648 | 0.113 |
| Manual | 0.765 | 0.496 | 0.739 |

These are RPC completion measurements, not measurements of physical calibration completion. Audible shutter activation independently confirms physical actuation in these experiments; receiving an RPC acknowledgement alone must not be interpreted as confirmation that calibration has completed. No completion indication or calibration-duration bound has been established. **Automatic FFC suppression from Manual mode alone remains unverified.** The separate locked test in section 4 now establishes ACK `00` with the lock retained afterward; the six RPC timings above do not characterize that locked case. Results do not establish other scenes or firmware. These evidence updates issue no hardware commands during development.

### Capture modes and recording (source-derived; not hardware-verified)

The four official Vue Pro UI modes correspond to only three recording-mode wire names:

| UI mode | RECORD_MODE | STILL_PERIOD |
| --- | --- | --- |
| Single | `PERIODIC_STILL` | `00` (zero) |
| Multiple | `PERIODIC_STILL` | 1..60 seconds; settings UI initially selects 1 |
| Time Lapse | `TIMELAPSE` | Not used to distinguish this mode |
| Video | `REALTIME_VIDEO` | Not used to distinguish this mode |

`recordingModeList()` includes PERIODIC twice for Single/Multiple, then TIMELAPSE and REALTIMEVIDEO for Vue Pro (`ConnectionState.java` 2559–2566). `SettingsCaptureFragment.java` 185–261 writes mode plus period (Single=0, Multiple=1); `updateCaptureMode()` at 1017–1037 interprets the same combination. `DashboardActivity.setCaptureMode()` at 2487–2513 and `getCaptureMode()` at 2530–2549 corroborate this. The dashboard remembers the Multiple period, default 1 (`mCapturePeriodMultiple`, line 197); it sets the period before mode for Multiple, whereas the settings fragment writes mode first. UI labels come from `resources/res/values/arrays.xml` 251–256; the seconds/fps labels are in `resources/res/layout/content_dashboard.xml` around 1433, 1503, 1569. This is source/UI evidence, not a tested four-mode firmware contract.

pyvuepro therefore exposes both the low-level `RecordingMode` and derived `CaptureMode`. `set_capture_mode()` checks STOPPED, reads the current recording mode, writes and verifies any required still period, and writes RECORD_MODE last only if it must change. This library sequencing keeps the period operation before a potentially rebooting mode write; it is an implementation policy, not a hardware-verified ordering requirement. Switching Single/Multiple while already PERIODIC_STILL needs only STILL_PERIOD. Multiple defaults to one second or accepts an explicit 1..60-second period. Time Lapse and Video do not silently change the other mode's period/framerate. The entire local sequence holds the existing RPC lock. Partial writes are possible if a later step fails; there is no automatic rollback, stop/start, retry, or replay.

`start_recording()` / `stop_recording()` send explicit `RECORD_STATUS` 1/0 rather than toggling cached state. The app uses this same control for Single capture; `RECORD_SNAPSHOT` remains Tyto-only according to its capability check. A Single capture may return to STOPPED before readback (an implementation consideration, not a newly observed hardware result). Strict verification reports that as a mismatch and never repeats the capture. Callers can explicitly choose ACK-only recording control; this is not proof that an image was saved.

The app disables mode/photo/video format changes while recording, and disables period/framerate editors (`SettingsCaptureFragment.setCaptureEnabled()`, 598–602; `DashboardActivity.java` 1257–1260, 1294–1303, 2487–2513). Typed configuration setters check RECORD_STATUS under the same transaction lock and raise `RecordingInProgress` instead of implicitly stopping recording. Tones remain independent 0/1 properties. `selectAnalogVideoType()` also queues FFC in the app (1847–1852); the library deliberately leaves this as a separate explicit action because that side effect has not been shown necessary on hardware.

SD status is source-derived: SD1_CARD_PRESENT 0/1 and FREE_SD1_SPACE unsigned little-endian first eight bytes (`Parameters.java` 1251–1268). `DashboardActivity.updateStorage()` at 2240–2250 interprets capacity as bytes, scales by 1024³, and labels the result GB. pyvuepro retains the exact integer, without floating-point conversion, in `get_available_capacity()` / `SDCardStatus.available_bytes`. With no card present, the aggregate status returns `available_bytes=None` and skips the potentially stale free-space read. A present card with zero capacity is distinct from an absent card; the two sequential reads are not a camera-side atomic snapshot.

## 7. Additional source-derived capability areas

`CameraProperties.java` lines 9–12 defines Vue Pro dashboard/settings lists plus radiometric additions. Lines 13–20 define Finch/Tyto lists; lines 22–113 select model and radiometric capabilities. Use these lists as a starting point, not a proof every firmware supports each property.

- PWM: `NUM_PWM_{1..4}_STATES` (u8: 2/3), `PWM_{1..4}_STATE` (u8: 1/2/3), `PWM_{1..4}_FUNCTION` (text) select per-channel behavior. Mappings `PWM_LUT_STATE_{1..3}`, `PWM_ROI_STATE_{1..3}`, `PWM_SCENE_STATE_{1..3}`, `PWM_REC_MODE_STATE_{1..3}` have only state indices and appear global per function, not per channel (`Parameters.java` 149 onward; `ConnectionState.java` 2069–2073, 2136–2153). The app's PWM palette writes use `getName()`, whereas its direct palette selection uses `getFwName()` (1798–1802). This source-level distinction is not a verified PWM wire contract; the direct Vue Pro Ironbow correction above does not verify PWM behavior. Typed PWM configuration remains deferred until mapping scope and encoding behavior are understood. `USB_PWM12_VP` is also referenced.
- **PWM support remains unverified:** `Parameters.PWMFunction.IR_SCENE_LOCK` (line 2498) has wire name `IR_SCENE_LOCK` and display label `Scene Lock`, but `functionsForDevice()` explicitly excludes it from both VUE_PRO and VUE_PRO_RAD lists (2546–2550). The standalone `R_`/`W_IR_SCENE_LOCK` property is now independently hardware-verified on 436-0016-00 / VUE_PRO_V3.3.2 (section 4). This does not verify a PWM scene-lock assignment or change the decision to defer PWM configuration; source filtering does not negate the observed standalone RPC behavior.
- USB Ethernet/TCP: `Parameters.TCPSupported()` (191–193) allows Finch and Tyto, excluding Vue Pro. A shared USB_INTERFACE enum is insufficient evidence of Vue Pro Ethernet support; defer typed implementation.
- Radiometry: `RAD_EMISSIVITY`, `RAD_AIR_TEMP`, `TARGET_RANGE`, `RAD_HUMIDITY`, `RAD_SKY_COND`, `TEMPERATURE_UNIT`, `SPOT_METER`, `SCENE_METER`, `RAD_APPLICATION`, `RAD_OT_ALT`, `RAD_OT_STL`, `RAD_OT_ALT_THRESH`, `RAD_OT_STL_THRESH`, plus radiometry source selectors. Defer typed implementation until exact units, scaling, bounds, and model support have been checked against `Parameters.validate()` and `ConnectionState` setters (2153–2308). Do not infer absolute temperatures from non-radiometric HDMI intensity.

## 8. Minimal known-working transport pattern

This is a single-session diagnostic example, not production code. Disconnect the Android app first. Requires Python 3 and Bleak. Use the device address from scanning rather than hardcoding it in the library.

```python
import asyncio
from bleak import BleakClient, BleakScanner

SERVICE = "7f955860-c6a2-5ca9-b6d2-57ca821554eb"
FUNCTION = "d451d7f5-60e8-5180-b0db-2678bbd5b913"
PARAM = "9f9de477-edf8-5926-aad0-605134c22deb"
RESULT = "9562d551-6284-536b-b545-5cf0bd4026ad"
CHANGED = "47ad301a-3234-51ce-ba8f-86c0c576d622"

async def main():
    device = await BleakScanner.find_device_by_filter(
        lambda d, a: (d.name or "") == "VP269010" or SERVICE in a.service_uuids,
        timeout=15,
    )
    if device is None:
        raise RuntimeError("Camera not found")
    async with BleakClient(device) as client:
        queue = asyncio.Queue()
        await client.start_notify(RESULT, lambda _, data: queue.put_nowait(bytes(data)))
        await client.start_notify(CHANGED, lambda _, data: print("Changed:", bytes(data)))
        await asyncio.sleep(1)
        await client.write_gatt_char(FUNCTION, b"R_IR_ROI", response=True)
        result = await asyncio.wait_for(queue.get(), 15)
        print(result.hex(), result[0])

asyncio.run(main())
```

This example exits/disconnects on failure. A reusable transport should implement the correlation and invalidation rules above rather than relying on a shared queue indefinitely.

## 9. Implementation plan for Codex

Adapt to the existing VSCode project; do not replace working code or impose a new package layout unnecessarily. First inspect the repository and existing test script. Proposed architecture:

1. Transport: Bleak discovery, connect/disconnect context manager, indications, serialized RPC, timeout/cancellation handling and optional debug tracing.
2. Registry: property name, read decoder, write encoder, allowed choices/ranges, capabilities, access mode, verification policy. Preserve raw bytes for unknown responses; avoid interpreting every ASCII-looking byte as text.
3. Typed camera API: identity, ROI, scene, palette, brightness, contrast, DDE/ACE/SSO, LED; then other model-supported properties. Expose raw read/write for explicitly selected experimental commands. Keep Manual as an explicit scene, not a claim of proven FFC suppression.
4. CLI: `scan`, `info`, `get`, `set`, `scene`, `palette`, `watch`; expose readback and raw hex output. Avoid implicit camera writes on connection; use an explicit action for FFC. Make write verification default for ordinary settings, configurable for actions and unusual values. For invalid ROI values, report mismatch rather than silently claiming success.
5. Unit tests: fake transport, exact bytes and order, unsigned 8/16/64 and signed 8-bit encodings, verified palette names and rejection behavior, model-specific enum aliases, ROI mismatch, write failure, delayed/unsolicited indications, cancellation, timeout invalidation, concurrent caller serialization, disconnect cleanup. Hardware integration tests opt-in; no destructive action or recording by default.
6. Maintain separate verified vs source-derived vs experimental documentation as new tests arrive.

Current pyvuepro implements the transport, typed settings/actions and capture/recording API described above with mocked Bluetooth tests. Property metadata includes source/verified evidence, notes, `may_reboot`, and `requires_stopped`; actions have separate ACK-only evidence metadata. Existing ordinary writable settings now have symmetric convenience getters/setters. Identity/SD remain read-only; DATETIME remains read-only in the typed API; gain writes remain deferred because `IRGain.supportsDevice()` (Parameters.java 3414–3416) excludes the target non-RAD Vue Pro despite the earlier verified gain read. All 14 official scenes and the additional verified Manual scene remain represented. No new hardware test was performed for these additions, and CLI/PWM/Ethernet/radiometry remain deferred.

Suggested API (adapt names to project):

```python
async with VuePro.connect(address) as camera:
    print(await camera.read_raw("IR_ROI"))
    await camera.set_scene(Scene.MANUAL)
    await camera.set_brightness(8192)
    await camera.set_contrast(64)
```

## 10. Next experiments

- Independently read part number/firmware to confirm the owner-specified `436-0016-00` / `VUE_PRO_V3.3.2` target and capture serial only if needed; avoid including serial/MAC in public logs unless desired.
- Quantify Manual vs Linear: fixed camera, stationary background ROI in OpenCV, introduce/remove warm object outside measurement ROI, compare intensity distributions and clipping. Repeat with same scene temperature and capture settings. No real CV performance data yet.
- Explicit FFC is now verified in Linear and Manual on VUE_PRO_V3.3.2. Characterize physical calibration completion and image effects, then observe automatic shutter behavior over 15–30 minutes and image drift. Automatic FFC suppression in Manual remains unverified; do not infer it from an inaudible shutter during a short experiment.
- Independently vary brightness/contrast, measure response and determine whether mapping is fixed. Test sensor gain behavior separately.
- Test persistence across power cycle; restore original settings after experiments.
- Characterize untested setters/values and other scene transitions with scene lock, temperature-triggered FFC behavior, quantitative AGC/transfer-function behavior, physical FFC completion while locked, and power-cycle persistence. The 12 setter interaction tests and earlier palette/FFC lock-retention tests are recorded in section 4; PWM scene-lock assignments remain unverified.
- Investigate the unknown characteristic, exact model capability differences, and remaining scene mappings; all nine direct Vue Pro palette mappings are now verified on VUE_PRO_V3.3.2, while PWM palette mappings remain unverified.

## 11. Prior capture attempts (avoid repeating)

Android 17 Samsung SM-S928U1: full HCI logging and snoop socket enabled, but TCP 8872 connection refused. Bugreport contained embedded `BTSNOOP_LOG_SUMMARY` decoded with AOSP `btsnooz.py` via extracted Base64 (whole report had decoding problems). Capture had 6990 packets: 3067 commands, 3923 events, zero ACL data, so no ATT traffic. Samsung SysDump did not export obvious HCI files. `PickENH_LOG_SUMMARY` and `QCENH_LOG_SUMMARY` remain unexplored. APK decompilation via JADX (11 errors, source mostly usable) recovered the protocol instead. No need to solve phone logging to implement the BLE client.
