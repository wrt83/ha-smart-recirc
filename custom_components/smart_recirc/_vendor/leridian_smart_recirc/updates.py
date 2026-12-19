"""Validate known notification fields; leave unknown extensions uninterpreted."""

from .errors import ProtocolError, UnsupportedAuthentication
from .framing import Frame
from .identifiers import Identifier as I
from .models import parse_pair, text
from .settings import SETTINGS, STATUS, byte_value, parse_schedules


def validate_update(frame: Frame) -> None:
    identifier, payload = frame.identifier, frame.payload
    if identifier == I.TEMPERATURE_PAIR:
        parse_pair(payload)
    elif identifier == I.IDENTITY:
        if len(payload) != 6 or payload == bytes(6):
            raise ProtocolError("Invalid controller identity")
    elif identifier == I.AUTH_STATE:
        if payload != b"\x00":
            raise UnsupportedAuthentication("Password authentication is not supported yet")
    elif identifier == I.NAME:
        text(payload)
    elif identifier == I.FIRMWARE:
        text(payload, maximum=24)
    elif identifier == I.SCHEDULES:
        parse_schedules(payload)
    elif identifier == I.TEMPERATURE_DIFFERENCES:
        if len(payload) != 2 or not 1 <= payload[0] <= payload[1] <= 30:
            raise ProtocolError("Invalid temperature differences")
    elif identifier == I.FLOW:
        byte_value(payload)
    elif identifier in STATUS.values():
        byte_value(payload, 0, 1)
    else:
        for setting in SETTINGS.values():
            if identifier == setting.identifier:
                byte_value(payload, setting.minimum, setting.maximum)
                break
