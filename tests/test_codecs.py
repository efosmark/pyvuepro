import unittest
from enum import Enum

from pyvuepro import DecodeError, Palette, Scene
from pyvuepro import properties as p
from pyvuepro.codecs import BooleanCodec, EnumCodec, IntegerCodec, TextCodec


class CodecTests(unittest.TestCase):
    def test_integer_wire_encodings(self):
        cases = [
            (IntegerCodec(1), 255, b"\xff"),
            (IntegerCodec(1, signed=True), -20, b"\xec"),
            (IntegerCodec(1, signed=True), -128, b"\x80"),
            (IntegerCodec(2), 8192, b"\x00\x20"),
            (IntegerCodec(2), 65535, b"\xff\xff"),
            (IntegerCodec(8), 2**64 - 1, b"\xff" * 8),
        ]
        for codec, value, wire in cases:
            with self.subTest(value=value):
                self.assertEqual(codec.encode(value), wire)
                self.assertEqual(codec.decode(wire), value)

    def test_exact_integer_lengths_and_error_payload(self):
        for size in (1, 2, 8):
            for payload in (b"", bytes(size - 1), bytes(size + 1)):
                with self.subTest(size=size, payload=payload):
                    with self.assertRaises(DecodeError) as ctx:
                        IntegerCodec(size).decode(payload)
                    self.assertEqual(ctx.exception.payload, payload)

    def test_sd_space_uses_first_eight_unsigned_bytes(self):
        self.assertEqual(
            p.FREE_SD1_SPACE.codec.decode(b"\xff" * 8 + b"extra"), 2**64 - 1
        )
        with self.assertRaises(DecodeError):
            p.FREE_SD1_SPACE.codec.decode(bytes(7))

    def test_roi_read_validator_and_write_choices_are_distinct(self):
        for value in (10, 25, 33, 50, 66, 75, 100):
            self.assertEqual(p.IR_ROI.codec.encode(value), bytes([value]))
        for value in (0, 5, 42):
            self.assertEqual(p.IR_ROI.codec.decode(bytes([value])), value)
            with self.assertRaises(ValueError):
                p.IR_ROI.codec.encode(value)

    def test_bounds_reject_before_encoding(self):
        for prop, values in (
            (p.TAU_BRIGHTNESS, (-1, 16384)),
            (p.TAU_CONTRAST, (-1, 256)),
            (p.TAU_DDE, (-21, 101)),
            (p.TAU_ACE, (-9, 9)),
            (p.TAU_SSO, (-1, 101)),
        ):
            for value in values:
                with self.subTest(prop=prop.name, value=value):
                    with self.assertRaises(ValueError):
                        prop.codec.encode(value)
        for value in (True, 1.5, "1"):
            with self.assertRaises(TypeError):
                IntegerCodec(1).encode(value)
        with self.assertRaises(DecodeError):
            p.TAU_ACE.codec.decode(b"\x09")

    def test_manual_and_verified_vue_pro_palette_names(self):
        self.assertEqual(EnumCodec(Scene).encode(Scene.MANUAL), b"Manual")
        for palette, wire in (
            (Palette.WHITE_HOT, b"WhiteHot"),
            (Palette.BLACK_HOT, b"BlackHot"),
            (Palette.GREEN_HOT, b"GreenHot"),
            (Palette.FUSION, b"Fusion"),
            (Palette.IRONBOW, b"Ironbow"),
            (Palette.LAVA, b"Lava"),
            (Palette.ARCTIC, b"Arctic"),
            (Palette.GREY_RED, b"GreyRed"),
            (Palette.INST_ALERT, b"InstAlert"),
        ):
            with self.subTest(palette=palette):
                self.assertEqual(p.IR_COLOR_LUT.codec.encode(palette), wire)
                self.assertEqual(p.IR_COLOR_LUT.codec.decode(wire), palette)
        with self.assertRaises(DecodeError):
            p.IR_COLOR_LUT.codec.decode(b"Ironbow1")
        with self.assertRaises(TypeError):
            EnumCodec(Scene).encode("Manual")

    def test_generic_enum_write_alias_remains_model_specific(self):
        class ModelSetting(str, Enum):
            DEFAULT = "Default"
            ALTERNATE = "Alternate"

        plain = EnumCodec(ModelSetting)
        aliased = EnumCodec(ModelSetting, ((ModelSetting.ALTERNATE, "AlternateWire"),))
        self.assertEqual(plain.encode(ModelSetting.ALTERNATE), b"Alternate")
        self.assertEqual(aliased.encode(ModelSetting.ALTERNATE), b"AlternateWire")
        self.assertEqual(aliased.encode(ModelSetting.DEFAULT), b"Default")
        self.assertEqual(aliased.decode(b"Alternate"), ModelSetting.ALTERNATE)
        with self.assertRaises(DecodeError):
            aliased.decode(b"AlternateWire")

    def test_text_strictness_and_upgrade_zero_exception(self):
        self.assertEqual(TextCodec().decode(b"Manual"), "Manual")
        self.assertEqual(p.FW_UPGRADE_VERSION.codec.decode(b"\x00"), "")
        for payload in (b"", b"\xff", b"Manual\x00", b"\x00"):
            with self.assertRaises(DecodeError):
                TextCodec().decode(payload)
        for text in ("", "Manual\x00"):
            with self.assertRaises(ValueError):
                TextCodec().encode(text)

    def test_boolean_is_binary_and_strict(self):
        codec = BooleanCodec()
        for value, wire in ((False, b"\x00"), (True, b"\x01")):
            self.assertEqual(codec.encode(value), wire)
            self.assertIs(codec.decode(wire), value)
        for payload in (b"", b"\x02", b"\x00\x00"):
            with self.assertRaises(DecodeError):
                codec.decode(payload)
        with self.assertRaises(TypeError):
            codec.encode(1)
