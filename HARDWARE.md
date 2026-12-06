# Hardware validation

Empirical results for [pyvuepro](README.md), kept separately from the [wire protocol reference](PROTOCOL.md). This is a record of reported bench experiments, not automated integration-test output or a certification of camera behavior.

## Test environment

| Item | Reference setup |
| --- | --- |
| Camera | FLIR Vue Pro, non-radiometric, part 436-0016-00 |
| Firmware | VUE_PRO_V3.3.2 |
| App reference | FLIR UAS 2 Android 2.2.4 |
| Host | Linux, BlueZ, Python/Bleak |
| Video observation | External HDMI capture |

Identity was read directly from the camera. The serial number and Bluetooth address are intentionally omitted. Experiments were run on one camera; other units and firmware may differ.

A successful write and matching readback establish stored/reported state, not necessarily the physical image effect. Visual inspection and audible shutter actuation are identified separately below.

## Coverage at a glance

| Area | Observed hardware evidence | Remaining limitations |
| --- | --- | --- |
| GATT/RPC | Read/write exchanges, ACKs, subscriptions | Unknown characteristic and change-event payloads |
| Identity and storage | Identity read, card present, capacity read | Capacity units inferred from app |
| Scene | Linear, Manual, Outdoor accepted | Other scenes and transitions |
| Scene lock | Both values, AGC suppression, periodic FFC suppression, setter interactions | Temperature-triggered FFC, persistence, quantitative mapping |
| ROI | 10/25/50/100 applied; invalid inputs coerced | 33/66/75 |
| Palettes | All nine read/write and visual effects | Other firmware |
| Zoom, flips, LED | Read/write and visual effects | Other firmware |
| Brightness/contrast | Reads/writes; visible effects in Manual | Quantitative transfer function and other firmware |
| DDE/ACE/SSO | Tested reads/writes | Image effects across scenes |
| FFC | ACK plus shutter activation in Linear/Manual | Physical actuation while locked and completion timing |
| Capture/output/recording | Read current settings | Configuration writes, actual file creation, reboot conditions |
| Keepalive | Successful 10- and 30-minute sessions | Intermittent disconnect cause |
| Custom scenes, PWM/serial, networking, radiometry | Primarily source-derived; no complete hardware validation | Further testing |

The code's property metadata may retain source-derived classifications for identity, SD, and capture-setting reads; the observations here are additional bench evidence and do not change the implementation.

## Read-only baseline

A read-only sweep returned the following current settings. These are example values, **not factory defaults or a recommended reset configuration**.

| Area | Reported values |
| --- | --- |
| Identity | Part 436-0016-00; firmware VUE_PRO_V3.3.2; upgrade version empty |
| Imaging | Linear, WhiteHot, ROI 100; brightness 8192, contrast 32, DDE 0, ACE 3, SSO 7, gain 2 |
| Orientation and LED | Zoom 100; both flips false; LED false |
| Formats | NTSC, FFF, MJPEG |
| Capture | Video, stopped; still period 1, time-lapse period 1, playback 5 fps |
| Tones | Recording false; snapshot false |
| SD card | Present; reported available capacity 1606877184 |

The SD capacity corresponds to approximately 1.496 GiB if interpreted as bytes, consistent with the app's displayed 1.5 GB. The units were not independently measured. The read sweep does not establish write or capture behavior.

## Scene lock and FFC

### Standalone lock discovery

`R_IR_SCENE_LOCK` initially returned `00`. Writing `01` returned ACK `00`, and subsequent readback was `01`. The camera remained in Linear with ROI 100, brightness 8192, contrast 64. Restoring `00` also verified.

With the lock enabled, moving a warm object into the scene did not visibly rescale the background. This is qualitative evidence of AGC suppression, not a calibrated fixed gain/offset measurement.

### Automatic FFC

Unlocked Linear observations (elapsed seconds from start of observation):

| Shutter event | Elapsed (s) | Interval (s) |
| --- | ---: | ---: |
| 1 | 118.73 | — |
| 2 | 359.90 | 241.17 |
| 3 | 598.65 | 238.75 |
| 4 | 840.72 | 242.07 |

Mean observed interval: 240.66 seconds. In unlocked Manual, events occurred at 18.70 and 260.16 seconds (interval 241.46 seconds). **Manual scene alone does not suppress periodic FFC.**

In a subsequent locked Linear experiment (ROI 100), no audible shutter events occurred over approximately one hour, compared with roughly 15 expected at the unlocked cadence. Unlocking immediately produced an audible shutter activation.

The timings are manually recorded audible observations. They establish suppression of the observed periodic shutter behavior under these conditions; they do not establish indefinite suppression, temperature-triggered behavior, or the exact internal timer implementation.

### Explicit FFC

Three commands in each unlocked scene returned ACK `00` and produced audible shutter activation.

| Scene | Trial 1 (s) | Trial 2 (s) | Trial 3 (s) |
| --- | ---: | ---: | ---: |
| Linear | 0.426 | 0.648 | 0.113 |
| Manual | 0.765 | 0.496 | 0.739 |

Times measure RPC completion, not physical calibration duration. A separate locked test returned ACK `00` and read back lock enabled before and after the command. Physical shutter actuation while locked was not independently reported, and no completion indication or stabilization interval has been established.

### Setter interactions

Each of the 12 tests below began with verified scene lock enabled, applied the setter, verified its readback, and read the resulting lock state. All writes and configuration restoration succeeded.

| Property | Original → requested | Lock afterward |
| --- | --- | --- |
| IR_ROI | 100 → 100 | Released |
| IR_ROI | 100 → 50 | Released |
| IR_SCENE | Linear → Linear | Preserved |
| IR_SCENE | Linear → Outdoor | Released |
| TAU_BRIGHTNESS | 8192 → 4096 | Preserved |
| TAU_CONTRAST | 64 → 128 | Preserved |
| TAU_DDE | 0 → 50 | Preserved |
| TAU_ACE | 3 → 8 | Preserved |
| TAU_SSO | 7 → 50 | Preserved |
| IR_ZOOM | 100 → 200 | Preserved |
| FLIP_HORIZONTALLY | true → false | Preserved |
| FLIP_VERTICALLY | true → false | Preserved |

Earlier palette changes and the explicit FFC command also preserved the lock.

No visible change was noticed during the locked Linear brightness/contrast tests. A stored setting may not control the active transfer function, or its effect may depend on the selected scene. These possibilities are hypotheses, not conclusions. Subsequent Manual-mode testing established visible brightness and contrast effects, described below.

Configure scene, ROI, and any other desired settings before locking. A scene transition may alter other properties; preserve actual pre-test state and restore lock last.

### Manual imaging scene

Before scene lock was identified, the hidden ASCII scene `Manual` was accepted with ACK `00` and read back correctly. Brightness `00 20` (8192, u16le) and contrast `40` (64, u8) were written and read back. The image did not appear to rescale during an initial hand-in-frame observation.

Subsequent visual testing confirmed that brightness and contrast affect Manual mode. Higher raw brightness darkened the image in WhiteHot; the useful indoor brightness range was roughly 7800–8200, depending on contrast. At brightness 8192, contrast around 10 was useful. These are scene-dependent observations, not factory defaults. No visible effect was observed in other tested scenes.

The [Tau 2 Product Specification, revision 140, section 3.3.2.6.4](https://www.termocam.it/pdf/termocamere/flirtau2/tau2_spec.pdf#page=37) documents Manual AGC as `clip(127 + (contrast / 64) * (input - brightness), 0, 255)`, where input is a 14-bit intensity. This is consistent with the observations but has not been quantitatively verified on this Vue Pro.

Attempts to select `AutoBright`, `OnceBright`, `Auto Bright`, `Once Bright`, `Auto_Bright`, and `Once_Bright` via `W_IR_SCENE` returned `ff`. These spellings are rejected on the tested firmware; this does not rule out another interface to the underlying Tau modes. An accidental `W_W_IR_SCENE` returned `fe`; the meaning of that code remains provisional.

The preliminary observation does not establish a fixed transfer function or disabled FFC. The later unlocked Manual shutter observations above directly establish that periodic FFC can continue.

## ROI

In Linear, raw ROI writes produced the following results:

| Requested | Actual readback | ACK |
| ---: | ---: | --- |
| 100 | 100 | `00` |
| 50 | 50 | `00` |
| 42 | 100 | `00` |
| 25 | 25 | `00` |
| 10 | 10 | `00` |
| 5 | 100 | `00` |
| 0 | 10 | `00` |

Immediate and delayed readbacks agreed in the initial test, and the scene remained Linear after each write. Zero is not a verified lock mechanism. The other UI choices (33/66/75) have not been independently exercised. Subsequent testing established that even an unchanged ROI write releases scene lock.

## Palettes

All nine Vue Pro palette values were successfully written, read back, and visually confirmed: WhiteHot, BlackHot, Fusion, Ironbow, GreenHot, Lava, Arctic, GreyRed, InstAlert.

### Ironbow encoding discrepancy

`W_IR_COLOR_LUT` with ASCII `Ironbow1` returned `FF`. Writing ASCII `Ironbow` returned `00`; `R_IR_COLOR_LUT` returned `Ironbow` and the video changed accordingly.

The app defines an Ironbow1 write alias; the operator also observed that selecting Ironbow in the official app failed to change the image. This is consistent with the alias discrepancy, but no app BLE trace was captured to establish the exact cause. The library uses Ironbow in both directions on the reference target; other firmware/model aliases remain unverified.

### Arctic timeout

During an earlier palette sweep, the write for Arctic completed but its verification read exceeded the former five-second RPC timeout. The session was invalidated. A fresh connection reported Arctic, establishing that the setting had been applied despite the timeout. A subsequent full palette sweep succeeded.

The default RPC timeout was increased to 15 seconds. This is additional response margin, not a guarantee or justification for reusing an invalid session.

## Imaging adjustments, zoom, orientation, and LED

A sweep of 22 setter operations passed, with semantic readback and restoration of original values.

| Property | Tested values |
| --- | --- |
| IR_ZOOM | 100, 200, 400 |
| TAU_DDE | −20, 0, 25, 50, 100 |
| TAU_ACE | −8, −4, 0, 4, 8 |
| TAU_SSO | 0, 25, 50, 75, 100 |
| FLIP_HORIZONTALLY | true, false |
| FLIP_VERTICALLY | true, false |

Zoom and image orientation visibly changed. ACE and SSO produced no apparent visual changes in Linear; the DDE effect was not established. Other scenes, untested intermediate values, and other firmware are outside the verified scope.

Combined write-plus-verification latency ranged from 1.295 to 3.366 seconds, with many results near 2.767 seconds. These are not individual RPC times or guaranteed bounds. The timing pattern's cause is unknown.

LED control also passed a physical toggle test. The external HDMI module's green indicator is separate from the camera LED and is not controlled by LED_ENABLED.

## Keepalive and connection reliability

With `keepalive_interval=5.0`, an initial ten-minute connection test remained valid and completed a final scene read.

During a later Linear automatic-FFC observation, a Bluetooth disconnect was reported when the next foreground operation attempted to change scene, after approximately 14 minutes of observation. The exact disconnection time and HCI reason are unknown. This did not establish whether keepalive, firmware, or the host transport was responsible.

A dedicated 30-minute test then succeeded with the same heartbeat interval, no foreground RPCs between initial and final scene reads, and session validity checked each second. All 59 periodic reports showed a valid session and running keepalive task. Sampled time since last completed RPC ranged from 0.06 to 5.93 seconds. These are sparse samples, not individual heartbeat latencies or a bound on the maximum idle period. A final Linear scene read succeeded.

The results support the connection-local keepalive mechanism under the tested conditions, but do not establish indefinite reliability. Record monotonic timestamps, RPC debug output, and HCI disconnection reason (e.g. using `btmon`) if failures recur.

## Remaining experiments

- Quantify intensity stability using a fixed camera, stationary measurement ROI, and a warm object introduced outside that ROI. Compare unlocked/locked and Linear/Manual.
- Independently vary brightness and contrast across scene and lock combinations. Measure the response instead of relying solely on visual inspection.
- Confirm physical shutter actuation during locked explicit FFC; characterize calibration completion, frame interruption, stabilization latency, and drift.
- Test temperature-triggered FFC and scene-lock persistence across power cycles; restore original settings afterward.
- Exercise remaining scene/ROI values, capture/recording workflows, format changes, and reboot behavior. Use a fresh connection after ambiguous writes and verify resulting state.
- Investigate unknown characteristic, change indications, PWM mapping scope, serial conflicts, and model-specific capabilities.

Hardware experiments should be explicit opt-in. Do not trigger recording, overwrite custom scenes, reset the camera, or change firmware as part of ordinary automated tests.

## Earlier protocol discovery attempts

Android 17 on a Samsung SM-S928U1: full HCI logging and snoop socket enabled, but TCP 8872 refused connections. The bug report contained embedded BTSNOOP_LOG_SUMMARY; AOSP btsnooz.py decoded the extracted Base64 into 6990 packets (3067 commands, 3923 events, zero ACL data). No ATT traffic was recovered. Samsung SysDump did not export obvious HCI files; PickENH_LOG_SUMMARY and QCENH_LOG_SUMMARY remain unexplored.

JADX decompilation of the Android APK (11 reported errors, mostly usable output) instead provided the protocol definitions. These earlier unsuccessful capture attempts are recorded to avoid repeating them.
