"""Settings observed in Android 4.3.3; independently implemented validation."""

from dataclasses import dataclass

from .errors import ProtocolError
from .identifiers import Identifier as I


@dataclass(frozen=True)
class Setting:
    identifier: I
    name: str
    minimum: int
    maximum: int
    unit: str | None = None


NUMBERS = {
    "sensitivity": Setting(I.SENSITIVITY, "Flow sensitivity", 1, 40),
    "dormant_minutes": Setting(I.DORMANT_MINUTES, "Dormant interval", 1, 60, "min"),
    "flow_delay": Setting(I.FLOW_DELAY, "Flow detection delay", 10, 200, "cs"),
    "initial_seconds": Setting(I.INITIAL_SECONDS, "Initial run time", 1, 60, "s"),
    "maximum_minutes": Setting(I.MAXIMUM_MINUTES, "Maximum run time", 1, 30, "min"),
}
SWITCHES = {
    "controller_enabled": Setting(I.CONTROLLER_ENABLED, "Controller enabled", 0, 1),
    "timers_enabled": Setting(I.TIMERS_ENABLED, "Timers enabled", 0, 1),
    "smart_timers_enabled": Setting(I.SMART_TIMERS_ENABLED, "Smart timers enabled", 0, 1),
    "dst_enabled": Setting(I.DST_ENABLED, "Daylight saving time", 0, 1),
}
SETTINGS = NUMBERS | SWITCHES
STATUS = {
    "pump_running": I.PUMP_RUNNING,
    "timer_active": I.TIMER_ACTIVE,
    "run_time_exceeded": I.RUN_TIME_EXCEEDED,
    "temperature_error": I.TEMPERATURE_ERROR,
}


def byte_value(payload: bytes, minimum: int = 0, maximum: int = 255) -> int:
    if len(payload) != 1 or not minimum <= payload[0] <= maximum:
        raise ProtocolError("Invalid byte field")
    return payload[0]


@dataclass(frozen=True)
class Schedule:
    slot: int
    start: str
    end: str
    weekdays: tuple[bool, ...]

    def encode(self) -> bytes:
        import re

        if type(self.slot) is not int or not 0 <= self.slot <= 9:
            raise ValueError("Schedule slot must be 0–9")
        for value in (self.start, self.end):
            if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
                raise ValueError("Schedule time must be HH:MM")
        if len(self.weekdays) != 7 or any(type(day) is not bool for day in self.weekdays):
            raise ValueError("Seven Monday–Sunday flags required")
        return (
            str(self.slot)
            + self.start.replace(":", "")
            + self.end.replace(":", "")
            + "".join("1" if day else "0" for day in self.weekdays)
        ).encode("ascii")


def parse_schedules(payload: bytes) -> tuple[Schedule, ...]:
    if len(payload) > 160 or len(payload) % 16:
        raise ProtocolError("Invalid schedule length")
    result = []
    try:
        data = payload.decode("ascii")
        for offset in range(0, len(data), 16):
            item = data[offset : offset + 16]
            if not item.isdigit() or any(c not in "01" for c in item[9:]):
                raise ValueError()
            slot = Schedule(
                int(item[0]),
                item[1:3] + ":" + item[3:5],
                item[5:7] + ":" + item[7:9],
                tuple(c == "1" for c in item[9:]),
            )
            slot.encode()
            result.append(slot)
        if len({item.slot for item in result}) != len(result):
            raise ValueError()
    except (ValueError, UnicodeError):
        raise ProtocolError("Invalid schedule contents") from None
    return tuple(sorted(result, key=lambda item: item.slot))
