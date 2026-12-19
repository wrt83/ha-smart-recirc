"""Decode the firmware 6.2.2 log format without inventing timezone metadata."""

from datetime import datetime

from .errors import ProtocolError


def parse_logs(payload: bytes, format_text: bytes) -> list[dict[str, str | bool | int | float]]:
    if format_text != b"YMDhmsftt" or len(payload) % 10:
        raise ProtocolError("Unsupported log format or incomplete record")
    result: list[dict[str, str | bool | int | float]] = []
    for offset in range(0, len(payload), 10):
        row = payload[offset : offset + 10]
        try:
            stamp = datetime(2000 + row[0], row[1], row[2], row[3], row[4], row[5] & 127)
        except ValueError:
            raise ProtocolError("Invalid log record") from None
        result.append(
            {
                "noncanonical_fraction": (row[9] & 15) > 9 or (row[9] >> 4) > 9,
                "controller_local_time": stamp.isoformat(),
                "pump_on": bool(row[5] & 128),
                "flow_pulses": row[6],
                "low_temperature_f": row[7] + (row[9] & 15) / 10,
                "high_temperature_f": row[8] + (row[9] >> 4) / 10,
            }
        )
    return result
