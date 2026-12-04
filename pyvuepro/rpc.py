"""Serialized, fail-closed RPC sessions for a protocol without request IDs."""

import asyncio
import logging
import math
import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from enum import Enum
from time import monotonic
from typing import Self

from .constants import FUNCTION, FUNCTION_PARAM, FUNCTION_RESULT, UNKNOWN, VALUE_CHANGED
from .errors import (
    ConnectionInvalidated,
    ProtocolError,
    ReconnectRequired,
    RpcTimeout,
    TransportError,
    VerificationError,
    WriteRejected,
)
from .transport import BluetoothTransport

_NAME = re.compile(r"[A-Z][A-Z0-9_]*\Z", re.ASCII)
_LOGGER = logging.getLogger(__name__)
# Only known setting/action values are safe to print. Identity, clock/location,
# and experimental payloads stay redacted even when this logger is set to DEBUG.
_DEBUG_VALUE_NAMES = frozenset(
    {
        "IR_SCENE",
        "IR_SCENE_LOCK",
        "IR_COLOR_LUT",
        "IR_ROI",
        "TAU_DDE",
        "TAU_ACE",
        "TAU_SSO",
        "TAU_BRIGHTNESS",
        "TAU_CONTRAST",
        "IR_ZOOM",
        "IR_GAIN",
        "LED_ENABLED",
        "FLIP_HORIZONTALLY",
        "FLIP_VERTICALLY",
        "ANALOG_VIDEO_TYPE",
        "STILL_FILE_TYPE",
        "IR_VIDEO_FILE_TYPE",
        "RECORD_STATUS",
        "RECORD_MODE",
        "STILL_PERIOD",
        "TIMELAPSE_PERIOD",
        "PLAYBACK_FRAMERATE",
        "RECORD_STATE_TONE",
        "SNAPSHOT_TONE",
        "SD1_CARD_PRESENT",
        "FREE_SD1_SPACE",
        "IR_DO_FFC",
        "SAVE_CUSTOM_SCENE",
    }
)


def _debug_payload(function: str, payload: bytes | None) -> str:
    if payload is None:
        return "<none>"
    if function.startswith(("R_", "W_")) and function[2:] in _DEBUG_VALUE_NAMES:
        return payload.hex(" ")
    return "<redacted>"


def validate_name(name: str) -> None:
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise ValueError("Expected an uppercase ASCII protocol identifier")


class SessionState(str, Enum):
    NEW = "new"
    CONNECTING = "connecting"
    READY = "ready"
    INVALID = "invalid"
    CLOSED = "closed"


@dataclass(frozen=True)
class ChangeEvent:
    payload: bytes
    property_name: str | None


@dataclass(frozen=True)
class RawWriteResult:
    ack: bytes
    readback: bytes | None
    reconnect_required: bool = False


class RpcSession:
    """One connection lifetime. Invalid/closed instances cannot be reopened.

    Timeout applies to each RPC, including its GATT writes. A setter and its
    optional readback share one lock; readback has a separate RPC deadline.
    No retries, initialization writes, or automatic change-event reads occur.
    Optional keepalive reads start only after setup and use the same RPC lock.
    """

    def __init__(
        self,
        transport: BluetoothTransport,
        *,
        timeout: float = 15.0,
        settle_delay: float = 1.0,
        connect_timeout: float = 30.0,
        cleanup_timeout: float = 5.0,
        subscribe_unknown: bool = False,
        keepalive_interval: float | None = None,
    ) -> None:
        for name, value in (
            ("timeout", timeout),
            ("connect_timeout", connect_timeout),
            ("cleanup_timeout", cleanup_timeout),
        ):
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")
        if not math.isfinite(settle_delay) or settle_delay < 0:
            raise ValueError("settle_delay must be finite and nonnegative")
        if keepalive_interval is not None and (
            isinstance(keepalive_interval, bool)
            or not math.isfinite(keepalive_interval)
            or keepalive_interval <= 0
        ):
            raise ValueError("keepalive_interval must be None or finite and positive")
        self._transport = transport
        self.timeout = timeout
        self._settle_delay = settle_delay
        self._connect_timeout = connect_timeout
        self._cleanup_timeout = cleanup_timeout
        self._subscribe_unknown = subscribe_unknown
        self._keepalive_interval = keepalive_interval
        self._keepalive_task: asyncio.Task[None] | None = None
        self._last_rpc_at = 0.0
        self._state = SessionState.NEW
        self.invalid_reason: ConnectionInvalidated | None = None
        self.cleanup_errors: list[Exception] = []
        self._lock = asyncio.Lock()
        self._transaction_owner: asyncio.Task[object] | None = None
        # Cleanup must not race an ATT write or a partially completed connect.
        self._io_lock = asyncio.Lock()
        self._pending: asyncio.Future[bytes] | None = None
        self._accept_result = False
        self._subscriptions: list[str] = []
        self._cleanup_task: asyncio.Task[None] | None = None
        # Bounded diagnostic queues retain recent events without growing forever.
        self.changes: asyncio.Queue[ChangeEvent] = asyncio.Queue(maxsize=256)
        self.unknown: asyncio.Queue[bytes] = asyncio.Queue(maxsize=256)
        self.unexpected_results: asyncio.Queue[bytes] = asyncio.Queue(maxsize=256)
        self._transport.set_disconnected_callback(self._on_disconnected)

    @property
    def state(self) -> SessionState:
        return self._state

    @property
    def is_valid(self) -> bool:
        return self._state is SessionState.READY and self._transport.is_connected

    @property
    def keepalive_interval(self) -> float | None:
        return self._keepalive_interval

    async def __aenter__(self) -> Self:
        await self.open()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def open(self) -> None:
        async with self._lock:
            if self._state is not SessionState.NEW:
                raise ConnectionInvalidated("Create a new session for each connection")
            self._state = SessionState.CONNECTING
            try:
                async with asyncio.timeout(self._connect_timeout):
                    async with self._io_lock:
                        await self._transport.connect()
                        self._check_connecting()
                        await self._subscribe(FUNCTION_RESULT, self._on_result)
                        await self._subscribe(VALUE_CHANGED, self._on_change)
                        if self._subscribe_unknown:
                            await self._subscribe(UNKNOWN, self._on_unknown)
                        await asyncio.sleep(self._settle_delay)
                        self._check_connecting()
                self._state = SessionState.READY
                # Allow a full idle interval after setup, without an initial RPC.
                self._last_rpc_at = monotonic()
                if self._keepalive_interval is not None:
                    self._keepalive_task = asyncio.create_task(
                        self._keepalive(), name="pyvuepro-keepalive"
                    )
            except asyncio.CancelledError:
                self._invalidate(ConnectionInvalidated("Connection setup cancelled"))
                await self._wait_cleanup()
                raise
            except Exception as exc:
                error = self.invalid_reason or (
                    exc
                    if isinstance(exc, ConnectionInvalidated)
                    else TransportError("Connection setup failed")
                )
                self._invalidate(error)
                await self._wait_cleanup()
                if error is exc:
                    raise
                raise error from exc

    def _check_connecting(self) -> None:
        if (
            self._state is not SessionState.CONNECTING
            or not self._transport.is_connected
        ):
            raise self.invalid_reason or ConnectionInvalidated(
                "Disconnected during setup"
            )

    async def _subscribe(self, uuid: str, callback: Callable[[bytes], None]) -> None:
        await self._transport.start_notify(uuid, callback)
        self._subscriptions.append(uuid)
        self._check_connecting()

    async def close(self) -> None:
        # Closing interrupts an in-flight result wait and prevents queued callers
        # from sending, rather than waiting behind a possibly hung transaction.
        self._state = SessionState.CLOSED
        self._fail_pending(ConnectionInvalidated("Session closed"))
        self._start_cleanup()
        await self._wait_cleanup()
        if (
            self._keepalive_task is not None
            and self._keepalive_task is not asyncio.current_task()
        ):
            await asyncio.shield(
                asyncio.gather(self._keepalive_task, return_exceptions=True)
            )

    def _start_cleanup(self) -> None:
        if (
            self._keepalive_task is not None
            and not self._keepalive_task.done()
            and self._keepalive_task is not asyncio.current_task()
        ):
            self._keepalive_task.cancel()
        if self._cleanup_task is None:
            self._cleanup_task = asyncio.create_task(self._cleanup())

    async def _keepalive(self) -> None:
        interval = self._keepalive_interval
        assert interval is not None
        try:
            while self._state is SessionState.READY:
                remaining = interval - (monotonic() - self._last_rpc_at)
                await asyncio.sleep(max(0.0, remaining))
                async with self.transaction() as transaction:
                    # Traffic completing while we slept or waited for the lock
                    # makes an already scheduled heartbeat redundant.
                    if monotonic() - self._last_rpc_at >= interval:
                        await transaction.read_raw("DATETIME")
        except asyncio.CancelledError:
            raise
        except ConnectionInvalidated:
            # The RPC/lifecycle engine owns the reason and disconnect attempt.
            pass
        except Exception as exc:
            error = TransportError("Unexpected keepalive failure")
            error.__cause__ = exc
            self._invalidate(error)
            await self._wait_cleanup()

    async def _wait_cleanup(self) -> None:
        if self._cleanup_task is not None:
            # A second cancellation must not cancel transport cleanup itself.
            await asyncio.shield(self._cleanup_task)

    async def _cleanup(self) -> None:
        # Do not join the keepalive here: an in-flight heartbeat can itself be
        # awaiting this cleanup after timeout/cancellation. close() joins it.
        async with self._io_lock:
            await self._disconnect()

    async def _disconnect(self) -> None:
        for uuid in reversed(self._subscriptions):
            try:
                async with asyncio.timeout(self._cleanup_timeout):
                    await self._transport.stop_notify(uuid)
            except Exception as exc:
                self.cleanup_errors.append(exc)
        self._subscriptions.clear()
        # Always try disconnect, even when notification removal failed.
        try:
            async with asyncio.timeout(self._cleanup_timeout):
                await self._transport.disconnect()
        except Exception as exc:
            self.cleanup_errors.append(exc)

    def _fail_pending(self, error: ConnectionInvalidated) -> None:
        if self._pending is not None and not self._pending.done():
            self._pending.set_exception(error)

    def _invalidate(self, reason: ConnectionInvalidated) -> None:
        if self._state in (SessionState.INVALID, SessionState.CLOSED):
            return
        self.invalid_reason = reason
        self._state = SessionState.INVALID
        self._fail_pending(reason)
        self._start_cleanup()

    def _on_disconnected(self) -> None:
        self._invalidate(ConnectionInvalidated("Bluetooth disconnected"))

    def _on_result(self, payload: bytes) -> None:
        payload = bytes(payload)
        if (
            self._state is not SessionState.READY
            or self._pending is None
            or self._pending.done()
            or not self._accept_result
        ):
            self._append_recent(self.unexpected_results, payload)
            self._invalidate(ProtocolError("Unexpected or duplicate FUNCTION_RESULT"))
            return
        self._pending.set_result(payload)

    @staticmethod
    def _append_recent(queue: asyncio.Queue[bytes], payload: bytes) -> None:
        if queue.full():
            queue.get_nowait()
        queue.put_nowait(payload)

    def _on_change(self, payload: bytes) -> None:
        payload = bytes(payload)
        try:
            name = payload.decode("ascii")
            validate_name(name)
        except (ValueError, UnicodeDecodeError):
            name = None
        if self.changes.full():
            self.changes.get_nowait()
        self.changes.put_nowait(ChangeEvent(payload, name))

    def _on_unknown(self, payload: bytes) -> None:
        self._append_recent(self.unknown, bytes(payload))

    def _ensure_ready(self) -> None:
        if self._state is SessionState.READY and not self._transport.is_connected:
            self._invalidate(ConnectionInvalidated("Bluetooth is no longer connected"))
        if not self.is_valid:
            raise self.invalid_reason or ConnectionInvalidated(
                f"Session is {self._state.value}; create and open a new session"
            )

    async def _exchange(self, function: str, parameter: bytes | None = None) -> bytes:
        """Caller holds the transaction lock. Register before either ATT write."""
        self._ensure_ready()
        future: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()
        self._pending = future
        self._accept_result = False
        started = monotonic()
        try:
            if _LOGGER.isEnabledFor(logging.DEBUG):
                _LOGGER.debug(
                    "RPC %s request payload=%s",
                    function,
                    _debug_payload(function, parameter),
                )
            async with asyncio.timeout(self.timeout):
                async with self._io_lock:
                    self._ensure_ready()
                    if parameter is not None:
                        await self._transport.write_gatt_char(
                            FUNCTION_PARAM, parameter, response=True
                        )
                        self._ensure_ready()
                    self._accept_result = True
                    await self._transport.write_gatt_char(
                        FUNCTION, function.encode("ascii"), response=True
                    )
                    self._ensure_ready()
                result = await future
                self._ensure_ready()
                # A completed wire exchange, independent of typed value decoding
                # or write application, proves recent command-channel activity.
                self._last_rpc_at = monotonic()
                if _LOGGER.isEnabledFor(logging.DEBUG):
                    _LOGGER.debug(
                        "RPC %s response=%s elapsed=%.3fs",
                        function,
                        _debug_payload(function, result),
                        self._last_rpc_at - started,
                    )
                return result
        except asyncio.CancelledError:
            _LOGGER.debug(
                "RPC %s cancelled elapsed=%.3fs", function, monotonic() - started
            )
            self._invalidate(
                ConnectionInvalidated(f"{function} cancelled after sending began")
            )
            await self._wait_cleanup()
            raise
        except TimeoutError as exc:
            _LOGGER.debug(
                "RPC %s timeout elapsed=%.3fs", function, monotonic() - started
            )
            error = RpcTimeout(
                f"{function} exceeded {self.timeout:g}s; reconnect before continuing"
            )
            self._invalidate(error)
            await self._wait_cleanup()
            raise error from exc
        except ConnectionInvalidated:
            _LOGGER.debug(
                "RPC %s invalidated elapsed=%.3fs", function, monotonic() - started
            )
            await self._wait_cleanup()
            raise
        except Exception as exc:
            # Exception messages from Bluetooth backends can contain addresses.
            _LOGGER.debug(
                "RPC %s transport failure (%s) elapsed=%.3fs",
                function,
                type(exc).__name__,
                monotonic() - started,
            )
            failure = TransportError(f"Uncertain transport failure during {function}")
            self._invalidate(failure)
            await self._wait_cleanup()
            raise failure from exc
        finally:
            self._pending = None
            self._accept_result = False
            if not future.done():
                future.cancel()
            elif not future.cancelled():
                # Failure can occur during a GATT write before awaiting the result.
                future.exception()

    async def raw_rpc(self, function: str, parameter: bytes | None = None) -> bytes:
        """Explicit experimental RPC; return uninterpreted FUNCTION_RESULT bytes.

        A supplied parameter is written first, even if it is empty. No ACK
        assumption or automatic retry is made. Arbitrary functions can change
        camera state; callers must choose them deliberately.
        """
        validate_name(function)
        if parameter is not None and not isinstance(parameter, bytes):
            raise TypeError("Raw parameters must be bytes")
        async with self.transaction() as transaction:
            return await transaction.raw_rpc(function, parameter)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator["RpcTransaction"]:
        """Serialize a compound operation. Use the handle for RPCs inside it.

        The handle is restricted to its owning task and context lifetime. This
        prevents accidental parallel RPCs or reuse after releasing the lock.
        There is no camera-side atomicity or rollback of completed writes.
        """
        task = asyncio.current_task()
        if task is None or task is self._transaction_owner:
            raise RuntimeError(
                "Use the active transaction handle; transactions cannot nest"
            )
        async with self._lock:
            self._ensure_ready()
            self._transaction_owner = task
            transaction = RpcTransaction(self, task)
            try:
                yield transaction
            finally:
                transaction._active = False
                self._transaction_owner = None

    async def read_raw(self, name: str) -> bytes:
        validate_name(name)
        return await self.raw_rpc(f"R_{name}")

    async def write_raw(
        self, name: str, payload: bytes, *, expected: bytes | None = None
    ) -> RawWriteResult:
        """Check ACK and optionally compare an exact raw readback."""
        if expected is not None and not isinstance(expected, bytes):
            raise TypeError("Expected raw readback must be bytes")

        def check(actual: bytes) -> None:
            if actual != expected:
                raise VerificationError(name, expected, actual, actual)

        return await self.write_checked(
            name, payload, check if expected is not None else None
        )

    async def write_checked(
        self,
        name: str,
        payload: bytes,
        check: Callable[[bytes], None] | None,
        *,
        disconnect_after_ack: bool = False,
    ) -> RawWriteResult:
        """Hold the lock across ACK and semantic readback checking."""
        validate_name(name)
        if not isinstance(payload, bytes):
            raise TypeError("Raw parameters must be bytes")
        async with self.transaction() as transaction:
            return await transaction.write_checked(
                name, payload, check, disconnect_after_ack=disconnect_after_ack
            )


class RpcTransaction:
    """Scoped access to the existing RPC engine while its lock is held."""

    def __init__(self, session: RpcSession, owner: asyncio.Task[object]) -> None:
        self._session = session
        self._owner = owner
        self._active = True

    def _check_owner(self) -> None:
        if not self._active or asyncio.current_task() is not self._owner:
            raise RuntimeError(
                "Transaction handle used outside its owning task/context"
            )

    async def raw_rpc(self, function: str, parameter: bytes | None = None) -> bytes:
        self._check_owner()
        validate_name(function)
        if parameter is not None and not isinstance(parameter, bytes):
            raise TypeError("Raw parameters must be bytes")
        return await self._session._exchange(function, parameter)

    async def read_raw(self, name: str) -> bytes:
        validate_name(name)
        return await self.raw_rpc(f"R_{name}")

    async def write_checked(
        self,
        name: str,
        payload: bytes,
        check: Callable[[bytes], None] | None,
        *,
        disconnect_after_ack: bool = False,
    ) -> RawWriteResult:
        self._check_owner()
        validate_name(name)
        if not isinstance(payload, bytes):
            raise TypeError("Raw parameters must be bytes")
        if disconnect_after_ack and check is not None:
            raise ValueError("Cannot read back on a session being retired")
        ack = await self._session._exchange(f"W_{name}", payload)
        if ack != b"\x00":
            raise WriteRejected(name, ack)
        if disconnect_after_ack:
            self._session._invalidate(ReconnectRequired(name))
            await self._session._wait_cleanup()
            return RawWriteResult(ack, None, reconnect_required=True)
        readback = None
        if check is not None:
            readback = await self._session._exchange(f"R_{name}")
            check(readback)
        return RawWriteResult(ack, readback)
