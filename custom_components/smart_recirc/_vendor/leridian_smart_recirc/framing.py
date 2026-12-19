"""Bounded framing inferred from observed TCP sessions."""

import struct
from dataclasses import dataclass

from .errors import ProtocolError

RESPONSE_HEADER = struct.Struct("<HI")
REQUEST_HEADER = struct.Struct("<HIB")
MAX_PAYLOAD = 4096


@dataclass(frozen=True, slots=True)
class Frame:
    identifier: int
    payload: bytes
    mode: int | None = None


def encode(frame: Frame, *, request: bool) -> bytes:
    """Encode an explicitly directed frame without assuming TCP segment boundaries."""
    if len(frame.payload) > MAX_PAYLOAD or not 0 <= frame.identifier <= 0xFFFFFFFF:
        raise ProtocolError("Frame exceeds bounds")
    if request:
        if frame.mode not in (0, 1):
            raise ProtocolError("Invalid request mode")
        return REQUEST_HEADER.pack(len(frame.payload), frame.identifier, frame.mode) + frame.payload
    if frame.mode is not None:
        raise ProtocolError("Response cannot contain a mode")
    return RESPONSE_HEADER.pack(len(frame.payload), frame.identifier) + frame.payload


class Decoder:
    """Incremental decoder. A malformed frame permanently invalidates the stream."""

    def __init__(self, *, request: bool = False) -> None:
        self.request = request
        self._buffer = bytearray()
        self._failed = False

    def feed(self, data: bytes) -> list[Frame]:
        if self._failed:
            raise ProtocolError("Decoder is invalid")
        # Bound input too: production readers use chunks <= 4096 bytes.
        if len(data) > 65536:
            self._failed = True
            raise ProtocolError("Input chunk exceeds bounds")
        self._buffer.extend(data)
        header = REQUEST_HEADER if self.request else RESPONSE_HEADER
        frames = []
        while len(self._buffer) >= header.size:
            values = header.unpack_from(self._buffer)
            length, identifier = values[:2]
            mode = values[2] if self.request else None
            if length > MAX_PAYLOAD or (self.request and mode not in (0, 1)):
                self._failed = True
                self._buffer.clear()
                raise ProtocolError("Invalid frame header")
            end = header.size + length
            if len(self._buffer) < end:
                break
            frames.append(Frame(identifier, bytes(self._buffer[header.size : end]), mode))
            del self._buffer[:end]
        return frames

    def finish(self) -> None:
        if self._failed or self._buffer:
            raise ProtocolError("Truncated or invalid stream")
