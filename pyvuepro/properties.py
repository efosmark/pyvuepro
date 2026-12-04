"""Initial registry; PROTOCOL.md remains the protocol reference.

Evidence describes the operation, not universal model/firmware support. Notes
limit verified claims to the observed values. Unlisted properties remain raw.
"""

from dataclasses import dataclass
from enum import Enum, IntEnum
from typing import Generic, TypeVar

from .codecs import (
    BooleanCodec,
    Codec,
    EnumCodec,
    IntegerCodec,
    IntegerEnumCodec,
    TextCodec,
)

T = TypeVar("T")


class Evidence(str, Enum):
    VERIFIED = "verified"
    SOURCE = "source"
    HYPOTHESIS = "hypothesis"


class Scene(str, Enum):
    AGRICULTURE = "Agriculture"
    CONTRAST = "Contrast"
    DEFAULT = "Default"
    FIRE = "Fire"
    INDOOR = "Indoor"
    INSPECTION = "Inspection"
    LINEAR = "Linear"
    MARITIME = "Maritime"
    OUTDOOR = "Outdoor"
    SAR = "SAR"
    SEA_OR_SKY = "SeaOrSky"
    WDR = "WDR"
    CUSTOM1 = "Custom1"
    CUSTOM2 = "Custom2"
    MANUAL = "Manual"


class Palette(str, Enum):
    WHITE_HOT = "WhiteHot"
    BLACK_HOT = "BlackHot"
    GREEN_HOT = "GreenHot"
    FUSION = "Fusion"
    IRONBOW = "Ironbow"
    LAVA = "Lava"
    ARCTIC = "Arctic"
    GREY_RED = "GreyRed"
    INST_ALERT = "InstAlert"


class AnalogVideoFormat(str, Enum):
    NTSC = "NTSC"
    PAL = "PAL"


class PhotoFormat(str, Enum):
    JPEG = "JPEG"
    FFF = "FFF"
    TIFF = "TIFF"


class IRVideoFormat(str, Enum):
    MJPEG = "MJPEG"
    H264 = "H264"
    TIFF = "TIFF"


class RecordingStatus(IntEnum):
    STOPPED = 0
    STARTED = 1


class RecordingMode(str, Enum):
    PERIODIC = "PERIODIC_STILL"
    TIMELAPSE = "TIMELAPSE"
    REALTIME_VIDEO = "REALTIME_VIDEO"


class CaptureMode(str, Enum):
    """Source-derived UI semantics, not four distinct wire recording modes."""

    SINGLE = "Single"
    MULTIPLE = "Multiple"
    TIMELAPSE = "Time Lapse"
    VIDEO = "Video"


class RebootPolicy(str, Enum):
    """Strict readback, or explicitly retire the session after a successful ACK."""

    VERIFY = "verify"
    RECONNECT_AFTER_ACK = "reconnect_after_ack"


@dataclass(frozen=True)
class Property(Generic[T]):
    name: str
    codec: Codec[T]
    writable: bool = False
    read_evidence: Evidence = Evidence.SOURCE
    write_evidence: Evidence | None = None
    notes: str = ""
    may_reboot: bool = False
    requires_stopped: bool = False


@dataclass(frozen=True)
class Action(Generic[T]):
    """An ACK-only operation with no assumed readable property or completion event."""

    name: str
    codec: Codec[T]
    evidence: Evidence = Evidence.SOURCE
    notes: str = ""


PART_NUMBER = Property("PART_NUMBER", TextCodec())
SERIAL_NUMBER = Property("SERIAL_NUMBER", TextCodec())
FW_VERSION = Property("FW_VERSION", TextCodec())
FW_UPGRADE_VERSION = Property("FW_UPGRADE_VERSION", TextCodec(zero_is_empty=True))
DATETIME = Property(
    "DATETIME", TextCodec(), notes="Read only here; clock writes use raw access."
)
SD1_CARD_PRESENT = Property(
    "SD1_CARD_PRESENT",
    BooleanCodec(),
    notes="Source: Parameters.SDCardPresent; no new hardware evidence.",
)
FREE_SD1_SPACE = Property(
    "FREE_SD1_SPACE",
    IntegerCodec(8, allow_trailing=True),
    notes="First eight bytes, unsigned LE. App treats as bytes (DashboardActivity.updateStorage); units not hardware-verified.",
)
IR_SCENE = Property(
    "IR_SCENE",
    EnumCodec(Scene),
    True,
    Evidence.VERIFIED,
    Evidence.VERIFIED,
    "Manual and Linear observed; other scenes source-derived. Manual does not prove FFC suppression.",
)
IR_COLOR_LUT = Property(
    "IR_COLOR_LUT",
    EnumCodec(Palette, ((Palette.IRONBOW, "Ironbow1"),)),
    True,
    Evidence.SOURCE,
    Evidence.SOURCE,
    "Vue Pro UI choices; Ironbow read/write asymmetry requires hardware verification.",
)
IR_ROI = Property(
    "IR_ROI",
    IntegerCodec(
        1, minimum=0, maximum=100, choices=frozenset({10, 25, 33, 50, 66, 75, 100})
    ),
    True,
    Evidence.VERIFIED,
    Evidence.VERIFIED,
    "10/25/50/100 applied on hardware; 33/66/75 source-only. Zero is not an AGC lock.",
)
TAU_BRIGHTNESS = Property(
    "TAU_BRIGHTNESS",
    IntegerCodec(2, minimum=0, maximum=16383),
    True,
    Evidence.VERIFIED,
    Evidence.VERIFIED,
    "8192 verified; range source-derived.",
)
TAU_CONTRAST = Property(
    "TAU_CONTRAST",
    IntegerCodec(1),
    True,
    Evidence.VERIFIED,
    Evidence.VERIFIED,
    "32/64 observed; range source-derived.",
)
TAU_DDE = Property(
    "TAU_DDE",
    IntegerCodec(1, signed=True, minimum=-20, maximum=100),
    True,
    Evidence.VERIFIED,
    Evidence.SOURCE,
    "Read 0 verified.",
)
TAU_ACE = Property(
    "TAU_ACE",
    IntegerCodec(1, signed=True, minimum=-8, maximum=8),
    True,
    Evidence.VERIFIED,
    Evidence.SOURCE,
    "Read 3 verified.",
)
TAU_SSO = Property(
    "TAU_SSO",
    IntegerCodec(1, minimum=0, maximum=100),
    True,
    Evidence.VERIFIED,
    Evidence.SOURCE,
    "Read 7 verified.",
)
IR_ZOOM = Property(
    "IR_ZOOM",
    IntegerCodec(2, choices=frozenset({100, 200, 400})),
    True,
    Evidence.SOURCE,
    Evidence.SOURCE,
)
IR_GAIN = Property(
    "IR_GAIN",
    IntegerCodec(1, minimum=1, maximum=2),
    read_evidence=Evidence.VERIFIED,
    notes="Read 2 verified. Source IRGain.supportsDevice limits writes to Vue Pro RAD/Tyto RAD, excluding target 436-0016-00; writes remain raw-only.",
)
LED_ENABLED = Property(
    "LED_ENABLED",
    BooleanCodec(),
    True,
    Evidence.VERIFIED,
    Evidence.VERIFIED,
)
FLIP_HORIZONTALLY = Property(
    "FLIP_HORIZONTALLY",
    BooleanCodec(),
    True,
    Evidence.SOURCE,
    Evidence.SOURCE,
)
FLIP_VERTICALLY = Property(
    "FLIP_VERTICALLY",
    BooleanCodec(),
    True,
    Evidence.SOURCE,
    Evidence.SOURCE,
)

# Vue Pro branch in application 2.2.4; firmware VUE_PRO_V3.3.2 / part
# 436-0016-00 is the requested target, not proof of firmware acceptance.
ANALOG_VIDEO_TYPE = Property(
    "ANALOG_VIDEO_TYPE",
    EnumCodec(AnalogVideoFormat),
    True,
    Evidence.SOURCE,
    Evidence.SOURCE,
    "Source: selectAnalogVideoType. App also queues FFC; library keeps FFC explicit. May disrupt capture.",
)
STILL_FILE_TYPE = Property(
    "STILL_FILE_TYPE",
    EnumCodec(PhotoFormat),
    True,
    Evidence.SOURCE,
    Evidence.SOURCE,
    "Source: stillFileTypeList Vue Pro branch. FFF does not establish radiometric capability.",
    requires_stopped=True,
)
IR_VIDEO_FILE_TYPE = Property(
    "IR_VIDEO_FILE_TYPE",
    EnumCodec(IRVideoFormat),
    True,
    Evidence.SOURCE,
    Evidence.SOURCE,
    "Source: irVideoFileTypeList Vue Pro branch; reboot timing/conditions unverified.",
    may_reboot=True,
    requires_stopped=True,
)
RECORD_STATUS = Property(
    "RECORD_STATUS",
    IntegerEnumCodec(RecordingStatus),
    True,
    Evidence.SOURCE,
    Evidence.SOURCE,
    "Source: RecordingState / toggleRecording. 2 is INVALID, not a typed command. Single capture may return to STOPPED before readback.",
)
RECORD_MODE = Property(
    "RECORD_MODE",
    EnumCodec(RecordingMode),
    True,
    Evidence.SOURCE,
    Evidence.SOURCE,
    "Source: recordingModeList includes PERIODIC twice; STILL_PERIOD disambiguates Single/Multiple. May reboot.",
    may_reboot=True,
    requires_stopped=True,
)
STILL_PERIOD = Property(
    "STILL_PERIOD",
    IntegerCodec(1, minimum=0, maximum=60),
    True,
    Evidence.SOURCE,
    Evidence.SOURCE,
    "Source: selectStillPeriod/updateCaptureMode; 0=Single, 1..60 seconds=Multiple in PERIODIC_STILL. Hertz flag is Finch-only.",
    requires_stopped=True,
)
TIMELAPSE_PERIOD = Property(
    "TIMELAPSE_PERIOD",
    IntegerCodec(1, minimum=1, maximum=60),
    True,
    Evidence.SOURCE,
    Evidence.SOURCE,
    "Source: selectTimelapsePeriod / dashboard UI, seconds; Vue Pro capability.",
    requires_stopped=True,
)
PLAYBACK_FRAMERATE = Property(
    "PLAYBACK_FRAMERATE",
    IntegerCodec(1, minimum=1, maximum=60),
    True,
    Evidence.SOURCE,
    Evidence.SOURCE,
    "Source: selectPlaybackFramerate / dashboard UI, frames per second; Vue Pro capability.",
    requires_stopped=True,
)
RECORD_STATE_TONE = Property(
    "RECORD_STATE_TONE",
    BooleanCodec(),
    True,
    Evidence.SOURCE,
    Evidence.SOURCE,
    "Source: selectRecordStateTone; independent from SNAPSHOT_TONE.",
)
SNAPSHOT_TONE = Property(
    "SNAPSHOT_TONE",
    BooleanCodec(),
    True,
    Evidence.SOURCE,
    Evidence.SOURCE,
    "Source: selectSnapshotTone; does not imply RECORD_SNAPSHOT support on Vue Pro.",
)
IR_DO_FFC = Action(
    "IR_DO_FFC",
    IntegerCodec(1, minimum=1, maximum=1),
    notes="Source: performFFC. ACK is not proof of physical FFC completion or automatic FFC suppression in Manual.",
)
SAVE_CUSTOM_SCENE = Action(
    "SAVE_CUSTOM_SCENE",
    IntegerCodec(1, minimum=1, maximum=2),
    notes="Source: saveCustomScene; overwrites slot 1 or 2. ACK-only; persistence unverified.",
)
