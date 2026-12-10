"""Byte-level link to an instrument.

:class:`Transport` is the small interface the SCPI layer needs. The real
implementation, :class:`VisaTransport`, uses PyVISA with the pure-Python
``pyvisa-py`` backend, so the same code would open a GPIB, USB or LAN
instrument given the right resource string. Unit tests substitute a scripted
fake that implements the same interface.
"""

from __future__ import annotations

import contextlib
from typing import Any, Protocol

import pyvisa
from pyvisa import constants

from rftest.drivers.errors import (
    InstrumentConnectionError,
    InstrumentTimeoutError,
    MalformedResponseError,
)


class Transport(Protocol):
    @property
    def timeout_s(self) -> float: ...

    @timeout_s.setter
    def timeout_s(self, value: float) -> None: ...

    def write(self, message: str) -> None: ...

    def read(self) -> str: ...

    def clear(self) -> None:
        """Discard anything buffered or still in flight from the instrument."""

    def close(self) -> None: ...


def socket_resource(host: str, port: int) -> str:
    """VISA resource string for a raw SCPI socket, e.g. ``TCPIP0::127.0.0.1::5025::SOCKET``."""
    return f"TCPIP0::{host}::{port}::SOCKET"


class VisaTransport:
    """PyVISA message-based resource with ``\\n`` termination."""

    def __init__(
        self,
        resource_name: str,
        timeout_s: float = 2.0,
        resource_manager: pyvisa.ResourceManager | None = None,
    ) -> None:
        self.resource_name = resource_name
        self._rm = resource_manager or pyvisa.ResourceManager("@py")
        try:
            self._res: Any = self._rm.open_resource(
                resource_name,
                read_termination="\n",
                write_termination="\n",
                timeout=int(timeout_s * 1000),
            )
        except Exception as exc:
            # Deliberately broad: pyvisa-py raises a bare Exception("could not
            # connect") on Windows, where the socket connect fails during open.
            raise InstrumentConnectionError(f"cannot open {resource_name}: {exc}") from exc

    @property
    def timeout_s(self) -> float:
        return float(self._res.timeout) / 1000.0

    @timeout_s.setter
    def timeout_s(self, value: float) -> None:
        self._res.timeout = int(value * 1000)

    def write(self, message: str) -> None:
        try:
            self._res.write(message)
        except (pyvisa.Error, OSError) as exc:
            raise InstrumentConnectionError(f"write to {self.resource_name} failed: {exc}") from exc

    def read(self) -> str:
        try:
            return str(self._res.read())
        except pyvisa.VisaIOError as exc:
            if exc.error_code == constants.StatusCode.error_timeout:
                raise InstrumentTimeoutError(
                    f"{self.resource_name}: no response within {self.timeout_s:.3f} s"
                ) from exc
            raise InstrumentConnectionError(f"read from {self.resource_name}: {exc}") from exc
        except UnicodeDecodeError as exc:
            # Garbage on the wire; the bytes were consumed, so the link is still usable.
            raise MalformedResponseError(f"{self.resource_name}: non-ASCII response") from exc
        except OSError as exc:
            raise InstrumentConnectionError(f"read from {self.resource_name}: {exc}") from exc

    def clear(self) -> None:
        try:
            self._res.clear()
        except (pyvisa.Error, OSError) as exc:
            raise InstrumentConnectionError(f"clear {self.resource_name}: {exc}") from exc

    def close(self) -> None:
        # Closing a dead link is not worth an exception.
        with contextlib.suppress(pyvisa.Error, OSError):
            self._res.close()
