"""Strict wire codecs. ASCII-looking integer bytes remain integers."""

from dataclasses import dataclass
from enum import Enum, IntEnum
from typing import Generic, Protocol, TypeVar

from .errors import DecodeError

T = TypeVar("T")
E = TypeVar("E", bound=Enum)
IntE = TypeVar("IntE", bound=IntEnum)


class Codec(Protocol[T]):
    def encode(self, value: T) -> bytes: ...

    def decode(self, payload: bytes) -> T: ...


@dataclass(frozen=True)
class IntegerCodec:
    size: int
    signed: bool = False
    minimum: int | None = None
    maximum: int | None = None
    choices: frozenset[int] | None = None
    allow_trailing: bool = False

    def _validate(self, value: int, *, writing: bool) -> None:
        if type(value) is not int:
            raise TypeError("Expected an integer (not a bool or float)")
        lower = -(1 << (8 * self.size - 1)) if self.signed else 0
        upper = (1 << (8 * self.size - int(self.signed))) - 1
        if not lower <= value <= upper:
            raise ValueError(f"Value {value} does not fit the wire integer")
        if self.minimum is not None and value < self.minimum:
            raise ValueError(f"Value {value} is below {self.minimum}")
        if self.maximum is not None and value > self.maximum:
            raise ValueError(f"Value {value} is above {self.maximum}")
        # Read validators can accept values the UI does not offer for writes.
        if writing and self.choices is not None and value not in self.choices:
            raise ValueError(f"Value {value} is not one of {sorted(self.choices)}")

    def encode(self, value: int) -> bytes:
        self._validate(value, writing=True)
        return value.to_bytes(self.size, "little", signed=self.signed)

    def decode(self, payload: bytes) -> int:
        if len(payload) < self.size or (
            not self.allow_trailing and len(payload) != self.size
        ):
            raise DecodeError(f"Expected {self.size} byte(s)", payload)
        value = int.from_bytes(payload[: self.size], "little", signed=self.signed)
        try:
            self._validate(value, writing=False)
        except ValueError as exc:
            raise DecodeError(str(exc), payload) from exc
        return value


@dataclass(frozen=True)
class TextCodec:
    zero_is_empty: bool = False

    def encode(self, value: str) -> bytes:
        if not isinstance(value, str):
            raise TypeError("Expected text")
        if not value or "\x00" in value:
            raise ValueError("Expected nonempty ASCII without NUL")
        return value.encode("ascii")

    def decode(self, payload: bytes) -> str:
        if self.zero_is_empty and payload == b"\x00":
            return ""
        if not payload or b"\x00" in payload:
            raise DecodeError("Expected nonempty ASCII without NUL", payload)
        try:
            return payload.decode("ascii")
        except UnicodeDecodeError as exc:
            raise DecodeError("Expected ASCII", payload) from exc


@dataclass(frozen=True)
class BooleanCodec:
    def encode(self, value: bool) -> bytes:
        if type(value) is not bool:
            raise TypeError("Expected a bool")
        return bytes([int(value)])

    def decode(self, payload: bytes) -> bool:
        if payload not in (b"\x00", b"\x01"):
            raise DecodeError("Expected one byte, 0 or 1", payload)
        return payload == b"\x01"


@dataclass(frozen=True)
class EnumCodec(Generic[E]):
    enum_type: type[E]
    # Optional model-specific write names; decoding always uses semantic values.
    write_aliases: tuple[tuple[E, str], ...] = ()

    def encode(self, value: E) -> bytes:
        if not isinstance(value, self.enum_type):
            raise TypeError(f"Expected {self.enum_type.__name__}")
        wire: str = str(value.value)
        for member, alias in self.write_aliases:
            if member == value:
                wire = alias
        return wire.encode("ascii")

    def decode(self, payload: bytes) -> E:
        text = TextCodec().decode(payload)
        try:
            return self.enum_type(text)
        except ValueError as exc:
            raise DecodeError(f"Unknown {self.enum_type.__name__}", payload) from exc


@dataclass(frozen=True)
class IntegerEnumCodec(Generic[IntE]):
    """A binary u8 enum, distinct from ASCII enum names and numeric text."""

    enum_type: type[IntE]

    def encode(self, value: IntE) -> bytes:
        if not isinstance(value, self.enum_type):
            raise TypeError(f"Expected {self.enum_type.__name__}")
        return IntegerCodec(1).encode(value.value)

    def decode(self, payload: bytes) -> IntE:
        value = IntegerCodec(1).decode(payload)
        try:
            return self.enum_type(value)
        except ValueError as exc:
            raise DecodeError(f"Unknown {self.enum_type.__name__}", payload) from exc
