"""Exception hierarchy for instrument control.

Every failure the harness can see while talking to an instrument maps to one
of these types, so test code can tell "the DUT failed" apart from "the
measurement could not be made". The second must never be reported as a pass.
"""

from __future__ import annotations

from dataclasses import dataclass


class InstrumentError(Exception):
    """Base class for anything that went wrong talking to an instrument."""


class InstrumentConnectionError(InstrumentError):
    """The instrument could not be opened, or the connection dropped."""


class InstrumentTimeoutError(InstrumentError):
    """No (complete) response arrived within the I/O timeout."""


class MalformedResponseError(InstrumentError):
    """A response arrived but could not be parsed as the expected type."""


class OutOfRangeError(InstrumentError):
    """A setting was refused before sending because it is outside the instrument's range."""


class VerificationError(InstrumentError):
    """A setting read back from the instrument differs from what was sent."""


@dataclass(frozen=True)
class ScpiError:
    code: int
    message: str

    def __str__(self) -> str:
        return f'{self.code:+d},"{self.message}"'


class ScpiErrorQueueError(InstrumentError):
    """The instrument reported one or more errors in its SCPI error queue."""

    def __init__(self, errors: list[ScpiError], context: str = "") -> None:
        self.errors = errors
        self.context = context
        joined = "; ".join(str(e) for e in errors)
        super().__init__(f"{context}: {joined}" if context else joined)
