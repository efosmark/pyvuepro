"""Initial registry; PROTOCOL.md remains the protocol reference.

Evidence describes the operation, not universal model/firmware support. Notes
limit verified claims to the observed values. Unlisted properties remain raw.
"""

from dataclasses import dataclass
from enum import Enum
from typing import Generic, TypeVar

from .codecs import BooleanCodec, Codec, EnumCodec, IntegerCodec, TextCodec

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


@dataclass(frozen=True)
class Property(Generic[T]):
    name: str
    codec: Codec[T]
    writable: bool = False
    read_evidence: Evidence = Evidence.SOURCE
    write_evidence: Evidence | None = None
    notes: str = ""


PART_NUMBER = Property("PART_NUMBER", TextCodec())
SERIAL_NUMBER = Property("SERIAL_NUMBER", TextCodec())
FW_VERSION = Property("FW_VERSION", TextCodec())
FW_UPGRADE_VERSION = Property("FW_UPGRADE_VERSION", TextCodec(zero_is_empty=True))
DATETIME = Property(
    "DATETIME", TextCodec(), notes="Read only here; clock writes use raw access."
)
SD1_CARD_PRESENT = Property("SD1_CARD_PRESENT", BooleanCodec())
FREE_SD1_SPACE = Property(
    "FREE_SD1_SPACE",
    IntegerCodec(8, allow_trailing=True),
    notes="First eight bytes, unsigned LE; units unverified.",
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
    notes="Read 2 verified; typed writes deferred pending model capability checks.",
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
