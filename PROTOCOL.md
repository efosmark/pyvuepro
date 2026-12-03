# FLIR Vue Pro BLE protocol

Reverse-engineering notes and implementation handoff | 2026-12-03

## 1. Scope and evidence

Goal: build an independent Linux/Python client for the FLIR Vue Pro camera using Bleak/BlueZ, with particular emphasis on stable thermal video for computer vision. The owner has a working HDMI capture setup. The BLE interface controls camera settings; it has not been shown to carry video.

Evidence labels used below:

- **Verified:** observed on the owner's physical camera.
- **Source:** derived from the decompiled Android application, not necessarily hardware-tested.
- **Hypothesis:** requires further investigation.

Camera tested: advertised name `VP123456`, address `AA:BB:CC:DD:EE:FF`. Exact part number and firmware version have not yet been queried. Do not assume every camera/firmware behaves identically. The Android package is `com.flir.vuepro`; `ConnectionState.java` refers to app version 2.2.4. The app covers Vue Pro, Finch, and Tyto families, including radiometric variants. Target Vue Pro first.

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

### Concurrency and error handling

One outstanding RPC per camera, including both writes for a setter. Use an `asyncio.Lock` covering the entire transaction and optional verification. The result payload has no visible correlation ID. Register the pending future before the first write so fast indications are not lost. Treat unexpected results as a protocol synchronization issue; do not silently reuse stale responses. On timeout, cancellation after sending, or uncertain transport failure, invalidate the connection and reconnect before issuing further RPCs. Avoid automatic retries for non-idempotent operations (FFC, recording, saving, reset). Official app uses 1800 ms timeout and up to 3 attempts; a configurable 5-second initial timeout worked in the test. Distinguish ATT write success, RPC ACK, and verified property application. Never automatically replay a write after reconnecting.

Source: `ConnectionState.java` 106–111, 186–352, 963–1044, 1047–1202, 470–479, 626–636.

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
| FREE_SD1_SPACE | u64le | Read; first 8 bytes, units not independently verified |
| IR_SCENE | text | Read/write; see scene list; Manual verified |
| IR_COLOR_LUT | text | Read/write; palette mapping below |
| IR_ROI | u8 | Read/write verified; discrete values above |
| TAU_DDE | i8 | Read/write, -20..100; read 0 verified |
| TAU_ACE | i8 | Read/write, -8..8; read 3 verified |
| TAU_SSO | u8 | Read/write, 0..100; read 7 verified |
| TAU_BRIGHTNESS | u16le | Read/write verified, 0..16383 |
| TAU_CONTRAST | u8 | Read/write verified, 0..255 |
| IR_ZOOM | u16le | Read/write; 100, 200, 400 = 1x, 2x, 4x |
| IR_GAIN | u8 | Read/write; 1 low, 2 high; app declares support for Vue Pro RAD/Tyto RAD, observed read 2 on test unit |
| FLIP_HORIZONTALLY | u8 | Read/write 0/1 |
| FLIP_VERTICALLY | u8 | Read/write 0/1 |
| LED_ENABLED | u8 | Read/write 0/1; toggle successfully tested |
| RECORD_STATUS | u8 | Read/write 0 stopped, 1 started |
| RECORD_MODE | text | Read/write; Vue Pro UI: PERIODIC_STILL, TIMELAPSE, REALTIME_VIDEO; change may reboot |
| IR_VIDEO_FILE_TYPE | text | Read/write; Vue Pro UI: MJPEG, H264, TIFF; change may reboot |
| STILL_FILE_TYPE | text | Read/write; Vue Pro UI: JPEG, FFF, TIFF |
| ANALOG_VIDEO_TYPE | text | Read/write NTSC/PAL; may disrupt HDMI capture |
| STILL_PERIOD | u8 | Read validator 0..60; periodic still UI bounds 1..60 |
| TIMELAPSE_PERIOD | u8 | Read/write 1..60 |
| PLAYBACK_FRAMERATE | u8 | Read/write 1..60 |
| RECORD_STATE_TONE | u8 | Read/write 0/1 |
| SNAPSHOT_TONE | u8 | Read/write 0/1 |
| BT_TX_POWER | u8 | Read/write 1..100; avoid casual changes |
| SERIAL_PROTOCOL | text | Read/write; UI offers PWM and MAVLINK; CANBUS exists in shared enum, not offered |
| SERIAL_DATA_RATE | text | Read/write 57600, 115200, 230400 |
| USB_INTERFACE | text | Read/write MASS_STORAGE, ETHERNET; model/firmware support unverified |

Source: `Parameters.java` constants 19–61, validator 1163 onward, enums 1677 onward; `ConnectionState.java` setters 1770–2386 and option lists 2481 onward. In particular `recordingModeList()` and `irVideoFileTypeList()` restrict shared enums by camera family. Serial mode changes in the official app also adjust conflicting PWM assignments; defer typed setter until these interactions are implemented.

### Palettes (Vue Pro UI, source only)

| Semantic/read name | Write ASCII |
| --- | --- |
| WhiteHot | WhiteHot |
| BlackHot | BlackHot |
| GreenHot | GreenHot |
| Fusion | Fusion |
| Ironbow | Ironbow1 |
| Lava | Lava |
| Arctic | Arctic |
| GreyRed | GreyRed |
| InstAlert | InstAlert |

The app uses `getFwName()` on write and `getName()` on read. Verify Ironbow's asymmetry on hardware before treating it as established. Other palettes exist in the shared enum but are not exposed for Vue Pro. Source: `Parameters.IRColorLut`, `ColorPalette.java`, `ConnectionState.irColorLutList()` and `selectIRColorLut()`.

### Scenes (Vue Pro UI, source)

Wire names: `Agriculture`, `Contrast`, `Default`, `Fire`, `Indoor`, `Inspection`, `Linear`, `Maritime`, `Outdoor`, `SAR`, `SeaOrSky`, `WDR`, `Custom1`, `Custom2`. Additional hidden `Manual` is hardware-verified. Custom display labels contain spaces, wire names do not. Source: `Parameters.IRScene`, `ConnectionState.irSceneList()`, `SettingSceneAdjustment.java`.

### Actions (source, not hardware-tested)

| Function | Argument | Notes |
| --- | --- | --- |
| IR_DO_FFC | `01` | Trigger flat-field correction; test in Manual |
| SAVE_CUSTOM_SCENE | `01` or `02` | Overwrites custom slot; explicit user request only |
| RECORD_SNAPSHOT | `01` | App support check restricts to Tyto; do not assume Vue Pro |
| DISABLE_BLUETOOTH | `01` | Can disconnect access; omit from normal CLI |
| FACTORY_RESET | `01` | Destructive; omit from normal CLI |
| UPGRADE_FW | `01` | Firmware operation; omit from normal CLI |

Source: `ConnectionState.java` 1948–1960, 2037–2081; `Parameters.java` 247–253. No blind probing of destructive commands.

## 7. Additional source-derived capability areas

`CameraProperties.java` lines 9–12 defines Vue Pro dashboard/settings lists plus radiometric additions. Lines 13–20 define Finch/Tyto lists; lines 22–113 select model and radiometric capabilities. Use these lists as a starting point, not a proof every firmware supports each property.

- PWM: `NUM_PWM_{1..4}_STATES` (u8: 2/3), `PWM_{1..4}_STATE` (u8: 1/2/3), `PWM_{1..4}_FUNCTION` (text). Mappings `PWM_LUT_STATE_{1..3}`, `PWM_ROI_STATE_{1..3}`, `PWM_SCENE_STATE_{1..3}`, `PWM_REC_MODE_STATE_{1..3}`. Inspect specific setters before implementing; do not assume all mappings share identical encoding. `USB_PWM12_VP` is also referenced.
- **Important lead:** `Parameters.PWMFunction.IR_SCENE_LOCK` (line 2498) has wire name `IR_SCENE_LOCK` and display label `Scene Lock`. This is a PWM function enum, NOT a confirmed standalone RPC. Investigate UI filtering and firmware support before attempting direct calls or changing PWM configuration. Could be relevant to fixed AGC and FFC.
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
        lambda d, a: (d.name or "") == "VP123456" or SERVICE in a.service_uuids,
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
        result = await asyncio.wait_for(queue.get(), 5)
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
5. Unit tests: fake transport, exact bytes and order, unsigned 8/16/64 and signed 8-bit encodings, palette asymmetry, ROI mismatch, write failure, delayed/unsolicited indications, cancellation, timeout invalidation, concurrent caller serialization, disconnect cleanup. Hardware integration tests opt-in; no destructive action or recording by default.
6. Maintain separate verified vs source-derived vs experimental documentation as new tests arrive.

Suggested API (adapt names to project):

```python
async with VuePro.connect(address) as camera:
    print(await camera.read_raw("IR_ROI"))
    await camera.set_scene(Scene.MANUAL)
    await camera.set_brightness(8192)
    await camera.set_contrast(64)
```

## 10. Next experiments

- Read part number, firmware and serial number to establish exact tested hardware; avoid including serial/MAC in public logs unless desired.
- Quantify Manual vs Linear: fixed camera, stationary background ROI in OpenCV, introduce/remove warm object outside measurement ROI, compare intensity distributions and clipping. Repeat with same scene temperature and capture settings. No real CV performance data yet.
- Test manual FFC in Manual, then observe automatic shutter behavior over 15–30 minutes and image drift. Do not claim FFC is disabled based only on an inaudible shutter during a short experiment.
- Independently vary brightness/contrast, measure response and determine whether mapping is fixed. Test sensor gain behavior separately.
- Test persistence across power cycle; restore original settings after experiments.
- Investigate `IR_SCENE_LOCK` PWM enum, unknown characteristic, exact model capability differences; test remaining palette and scene mappings safely.

## 11. Prior capture attempts (avoid repeating)

Android 17 Samsung SM-S928U1: full HCI logging and snoop socket enabled, but TCP 8872 connection refused. Bugreport contained embedded `BTSNOOP_LOG_SUMMARY` decoded with AOSP `btsnooz.py` via extracted Base64 (whole report had decoding problems). Capture had 6990 packets: 3067 commands, 3923 events, zero ACL data, so no ATT traffic. Samsung SysDump did not export obvious HCI files. `PickENH_LOG_SUMMARY` and `QCENH_LOG_SUMMARY` remain unexplored. APK decompilation via JADX (11 errors, source mostly usable) recovered the protocol instead. No need to solve phone logging to implement the BLE client.
