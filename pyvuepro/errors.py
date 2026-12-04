"""Errors retain wire evidence where it helps further investigation."""


class VueProError(Exception):
    """Base library error."""


class ConnectionInvalidated(VueProError):
    """Create a fresh session before sending another request."""


class ProtocolError(ConnectionInvalidated):
    """An uncorrelated or otherwise unexpected RPC result arrived."""


class RpcTimeout(ConnectionInvalidated, TimeoutError):
    """A complete RPC, including ATT writes, exceeded its deadline."""


class TransportError(ConnectionInvalidated):
    """An uncertain Bluetooth failure invalidated the session."""


class ReconnectRequired(ConnectionInvalidated):
    """An acknowledged configuration change deliberately retired this session."""

    def __init__(self, name: str) -> None:
        self.name = name
        super().__init__(
            f"{name} acknowledged; reconnect and read back before continuing"
        )


class RecordingInProgress(VueProError):
    """Stop recording explicitly before changing capture configuration."""


class DecodeError(VueProError, ValueError):
    def __init__(self, message: str, payload: bytes) -> None:
        self.payload = payload
        super().__init__(f"{message}: {payload.hex(' ')}")


class WriteRejected(VueProError):
    def __init__(self, name: str, response: bytes) -> None:
        self.name = name
        self.response = response
        super().__init__(f"W_{name} returned {response.hex(' ')}; expected exactly 00")


class VerificationError(VueProError):
    def __init__(
        self, name: str, expected: object, actual: object, payload: bytes
    ) -> None:
        self.name = name
        self.expected = expected
        self.actual = actual
        self.payload = payload
        super().__init__(f"{name}: requested {expected!r}, read back {actual!r}")
