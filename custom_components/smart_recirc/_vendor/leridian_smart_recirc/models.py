"""Typed snapshots. Raw probe values deliberately carry no assumed units."""

import math
import re
from dataclasses import dataclass

from .errors import ProtocolError


@dataclass(frozen=True, slots=True)
class DeviceInfo:
    identity: str
    name: str
    firmware: str


@dataclass(frozen=True, slots=True)
class LiveState:
    probe_values: tuple[float, float]


def text(payload: bytes, *, maximum: int = 64) -> str:
    try:
        value = payload.decode("utf-8")
    except UnicodeDecodeError:
        raise ProtocolError("Invalid text encoding") from None
    if not value or len(value) > maximum or any(ord(c) < 32 for c in value):
        raise ProtocolError("Invalid text value")
    return value


def parse_pair(payload: bytes) -> tuple[float, float]:
    value = text(payload, maximum=40)
    if not re.fullmatch(r"-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?", value):
        raise ProtocolError("Invalid probe pair")
    a, b = map(float, value.split(","))
    if not all(math.isfinite(x) and -200 <= x <= 500 for x in (a, b)):
        raise ProtocolError("Probe value outside representable range")
    return a, b
