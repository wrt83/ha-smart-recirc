"""Public exceptions, deliberately excluding payloads and credentials."""


class RecircError(Exception):
    """Base controller error."""


class ProtocolError(RecircError):
    """Invalid or unexpected response."""


class ConnectionError(RecircError):
    """Connection failed or closed."""


class RequestTimeout(ConnectionError):
    """A bounded request did not complete."""


class UnsupportedAuthentication(RecircError):
    """Password authentication is not yet verified."""
