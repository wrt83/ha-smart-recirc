"""Serialized, bounded client with no implicit device writes or command replay."""

import asyncio
import math
import socket
from collections.abc import Callable
from contextlib import suppress
from dataclasses import replace

from .errors import (
    ConnectionError,
    ProtocolError,
    RecircError,
    RequestTimeout,
    UnsupportedAuthentication,
)
from .framing import MAX_PAYLOAD, RESPONSE_HEADER, Frame, encode
from .identifiers import Identifier
from .logs import parse_logs
from .models import DeviceInfo, LiveState, parse_pair, text
from .settings import SETTINGS, STATUS, Schedule, byte_value, parse_schedules
from .updates import validate_update


class Client:
    """One request at a time; timeout/cancellation discards the connection."""

    def __init__(self, host: str, port: int = 5438, *, timeout: float = 5) -> None:
        if not host or not 1 <= port <= 65535 or timeout <= 0 or not math.isfinite(timeout):
            raise ValueError("Invalid connection settings")
        self.host, self.port, self.timeout = host, port, timeout
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._lock = asyncio.Lock()
        self.on_frame: Callable[[Frame], None] | None = None
        self.latest: dict[int, Frame] = {}
        self.frames_received = 0
        self.unsolicited_frames = 0
        self._reader_task: asyncio.Task[None] | None = None
        self._pending: tuple[int, asyncio.Future[bytes]] | None = None
        self._log_queue: asyncio.Queue[bytes | RecircError] | None = None
        self._frame_event = asyncio.Event()
        self.disconnected = asyncio.Event()
        self.disconnected.set()
        self.last_error: RecircError | None = None
        self.requests = 0
        self.connections = 0

    @property
    def connected(self) -> bool:
        return self._writer is not None and not self._writer.is_closing()

    async def _close(self) -> None:
        task, self._reader_task = self._reader_task, None
        if task and task is not asyncio.current_task():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        writer = self._writer
        self._reader = self._writer = None
        self.disconnected.set()
        if writer:
            writer.close()
            with suppress(OSError, TimeoutError):
                async with asyncio.timeout(1):
                    await writer.wait_closed()

    async def close(self) -> None:
        """Release the connection after any active request finishes."""
        async with self._lock:
            await self._close()

    async def read(self, identifier: Identifier) -> bytes:
        """Read an allowlisted field."""
        if not isinstance(identifier, Identifier):
            raise ValueError("Only verified read identifiers are supported")
        async with self._lock:
            return await self._exchange(identifier)

    async def _connect(self) -> None:
        if self.connected:
            return
        await self._close()
        self._reader, self._writer = await asyncio.open_connection(
            self.host, self.port, limit=MAX_PAYLOAD + RESPONSE_HEADER.size
        )
        # Detect dead peers without application-level polling. Supported Linux
        # keepalive settings bound black-hole detection to approximately 90 s.
        sock = self._writer.get_extra_info("socket")
        if sock is not None:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            for name, value in (("TCP_KEEPIDLE", 60), ("TCP_KEEPINTVL", 10), ("TCP_KEEPCNT", 3)):
                option = getattr(socket, name, None)
                if option is not None:
                    with suppress(OSError):
                        sock.setsockopt(socket.IPPROTO_TCP, option, value)
        self.connections += 1
        self.latest.clear()
        self.last_error = None
        self.disconnected.clear()
        self._reader_task = asyncio.create_task(self._receive(), name="smart_recirc_reader")

    async def _receive(self) -> None:
        """The only stream reader; route interleaved responses and notifications."""
        assert self._reader is not None
        error: RecircError = ConnectionError("Controller disconnected")
        try:
            while True:
                # Idle sessions have no telemetry timeout: updates can be change-only.
                first = await self._reader.readexactly(1)
                async with asyncio.timeout(self.timeout):
                    header = first + await self._reader.readexactly(RESPONSE_HEADER.size - 1)
                    length, identifier = RESPONSE_HEADER.unpack(header)
                    if length > MAX_PAYLOAD:
                        raise ProtocolError("Response exceeded payload bound")
                    payload = await self._reader.readexactly(length)
                frame = Frame(identifier, payload)
                validate_update(frame)
                self._frame_event.set()
                self.frames_received += 1
                pending = self._pending
                matched = pending is not None and pending[0] == identifier and not pending[1].done()
                if not matched:
                    self.unsolicited_frames += 1
                if identifier == Identifier.LOGS:
                    if self._log_queue is not None:
                        try:
                            self._log_queue.put_nowait(payload)
                        except asyncio.QueueFull:
                            raise ProtocolError("Log queue exceeded bounds") from None
                else:
                    if identifier in Identifier._value2member_map_:
                        self.latest[identifier] = frame
                    if self.on_frame:
                        self.on_frame(frame)
                if matched:
                    assert pending is not None
                    pending[1].set_result(payload)
        except asyncio.CancelledError:
            raise
        except RecircError as exc:
            error = exc
        except TimeoutError:
            error = RequestTimeout("Incomplete controller frame timed out")
        except (OSError, asyncio.IncompleteReadError):
            pass
        finally:
            self._frame_event.set()
            self.last_error = error
            if self._pending and not self._pending[1].done():
                self._pending[1].set_exception(error)
            if self._log_queue is not None and not self._log_queue.full():
                self._log_queue.put_nowait(error)
            if self._writer:
                self._writer.close()
            self.disconnected.set()

    async def _exchange(
        self,
        identifier: Identifier,
        writes: tuple[Frame, ...] = (),
    ) -> bytes:
        future: asyncio.Future[bytes] | None = None
        try:
            async with asyncio.timeout(self.timeout):
                await self._connect()
                assert self._writer is not None
                future = asyncio.get_running_loop().create_future()
                self._pending = (identifier, future)
                for frame in writes:
                    self._writer.write(encode(frame, request=True))
                self._writer.write(encode(Frame(identifier, b"", 0), request=True))
                await self._writer.drain()
                self.requests += 1
                return await future
        except asyncio.CancelledError:
            await self._close()
            raise
        except TimeoutError:
            await self._close()
            raise RequestTimeout("Controller response timed out") from None
        except OSError:
            await self._close()
            raise ConnectionError("Controller connection failed") from None
        except RecircError:
            await self._close()
            raise
        finally:
            self._pending = None
            if future is not None and future.done() and not future.cancelled():
                future.exception()  # Consume failures if cancellation interrupted drain.

    async def identify(self) -> DeviceInfo:
        identity = await self.read(Identifier.IDENTITY)
        if len(identity) != 6 or identity == bytes(6):
            await self.close()
            raise ProtocolError("Invalid controller identity")
        auth = await self.read(Identifier.AUTH_STATE)
        if auth != b"\x00":
            await self.close()
            raise UnsupportedAuthentication("Password authentication is not supported yet")
        name = text(await self.read(Identifier.NAME))
        firmware = text(await self.read(Identifier.FIRMWARE), maximum=24)
        return DeviceInfo(identity.hex(), name, firmware)

    async def read_state(self) -> LiveState:
        return LiveState(parse_pair(await self.read(Identifier.TEMPERATURE_PAIR)))

    async def read_details(self) -> dict[str, int | bool | tuple[int, ...]]:
        values: dict[str, int | bool | tuple[int, ...]] = {}
        for key, setting in SETTINGS.items():
            values[key] = byte_value(
                await self.read(setting.identifier), setting.minimum, setting.maximum
            )
        for key, identifier in STATUS.items():
            values[key] = bool(byte_value(await self.read(identifier), 0, 1))
        values["flow"] = byte_value(await self.read(Identifier.FLOW))
        pair = await self.read(Identifier.TEMPERATURE_DIFFERENCES)
        if len(pair) != 2 or not 1 <= pair[0] <= pair[1] <= 30:
            raise ProtocolError("Invalid temperature differences")
        values["temperature_differences"] = tuple(pair)
        return values

    async def set_setting(self, key: str, value: int) -> None:
        setting = SETTINGS[key]
        if type(value) is not int or not setting.minimum <= value <= setting.maximum:
            raise ValueError("Setting outside supported range")
        async with self._lock:
            byte_value(await self._exchange(setting.identifier), setting.minimum, setting.maximum)
            result = await self._exchange(
                setting.identifier, (Frame(setting.identifier, bytes([value]), 1),)
            )
            if result != bytes([value]):
                raise ProtocolError("Setting readback did not match; command not retried")

    async def set_temperature_differences(self, low: int, high: int) -> None:
        if type(low) is not int or type(high) is not int or not 1 <= low <= high <= 30:
            raise ValueError("Require 1 <= low <= high <= 30 Fahrenheit degrees")
        async with self._lock:
            await self._exchange(Identifier.TEMPERATURE_DIFFERENCES)
            payload = bytes([low, high])
            result = await self._exchange(
                Identifier.TEMPERATURE_DIFFERENCES,
                (Frame(Identifier.TEMPERATURE_DIFFERENCES, payload, 1),),
            )
            if result != payload:
                raise ProtocolError("Temperature differences readback did not match")

    async def get_schedules(self) -> tuple[Schedule, ...]:
        return parse_schedules(await self.read(Identifier.SCHEDULES))

    async def update_schedule(
        self, schedule: Schedule | None, slot: int, expected: tuple[Schedule, ...]
    ) -> tuple[Schedule, ...]:
        if type(slot) is not int or not 0 <= slot <= 9 or (schedule and schedule.slot != slot):
            raise ValueError("Invalid schedule slot")
        payload = schedule.encode() if schedule else bytes([slot])
        command = Identifier.SET_SCHEDULE if schedule else Identifier.DELETE_SCHEDULE
        async with self._lock:
            current = parse_schedules(await self._exchange(Identifier.SCHEDULES))
            if current != expected:
                raise ProtocolError("Schedules changed; refresh before editing")
            if [item.slot for item in current] != list(range(len(current))):
                raise ProtocolError("Non-contiguous schedule indices")
            if (schedule and slot > len(current)) or (not schedule and slot >= len(current)):
                raise ValueError("New schedules must append at the next index")
            desired_items = [item for item in current if item.slot != slot]
            if schedule:
                desired_items.append(schedule)
                desired_items.sort(key=lambda item: item.slot)
            else:
                # Firmware compacts later indices after deleting a record.
                desired_items = [
                    replace(item, slot=index) for index, item in enumerate(desired_items)
                ]
            desired = tuple(desired_items)
            actual = parse_schedules(
                await self._exchange(Identifier.SCHEDULES, (Frame(command, payload, 1),))
            )
            if actual != desired:
                raise ProtocolError("Schedule readback mismatch; command not retried")
            return actual

    async def trigger(self, start: bool) -> bool:
        async with self._lock:
            if not start and byte_value(await self._exchange(Identifier.TIMER_ACTIVE), 0, 1):
                raise ValueError("Cannot stop while a schedule is active")
            result = await self._exchange(
                Identifier.PUMP_RUNNING, (Frame(Identifier.TRIGGER, bytes([int(start)]), 1),)
            )
            try:
                async with asyncio.timeout(self.timeout):
                    while True:
                        self._frame_event.clear()
                        latest = self.latest.get(Identifier.PUMP_RUNNING)
                        if latest is not None:
                            result = latest.payload
                        if bool(byte_value(result, 0, 1)) == start:
                            return start
                        if not self.connected:
                            raise ConnectionError("Disconnected before pump confirmation")
                        await self._frame_event.wait()
            except asyncio.CancelledError:
                await self._close()
                raise
            except TimeoutError:
                await self._close()
                raise RequestTimeout("Pump state did not confirm command; not retried") from None

    async def get_logs(self) -> dict[str, object]:
        async with self._lock:
            try:
                format_text = await self._exchange(Identifier.LOG_FORMAT)
                if format_text != b"YMDhmsftt":
                    raise ProtocolError("Unsupported log format")
                assert self._reader is not None and self._writer is not None
                chunks: list[bytes] = []
                self._log_queue = asyncio.Queue(maxsize=128)
                total = 0
                async with asyncio.timeout(15):
                    self._writer.write(encode(Frame(Identifier.LOGS, b"", 0), request=True))
                    await self._writer.drain()
                    self.requests += 1
                    while True:
                        if self.disconnected.is_set():
                            raise self.last_error or ConnectionError("Log connection closed")
                        try:
                            async with asyncio.timeout(2):
                                data = await self._log_queue.get()
                        except TimeoutError:
                            break
                        if isinstance(data, RecircError):
                            raise data
                        total += len(data)
                        if total > 1_048_576:
                            raise ProtocolError("Log transfer exceeded bounds")
                        chunks.append(data)
                return {
                    "records": parse_logs(b"".join(chunks), format_text),
                    "complete": False,
                    "completion_reason": "idle_timeout_no_protocol_end_marker",
                }
            except TimeoutError:
                raise RequestTimeout("Log retrieval exceeded deadline") from None
            except OSError:
                raise ConnectionError("Log connection failed") from None
            finally:
                self._log_queue = None
                # No log end marker: abandon this session, then HA reconnects.
                await self._close()
