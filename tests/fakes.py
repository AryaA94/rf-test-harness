"""Test doubles shared by the unit tests."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable

from rftest.drivers.errors import InstrumentTimeoutError

Responder = Callable[[str], str | None]


class FakeTransport:
    """In-memory transport. A responder maps each written line to a reply (or None).

    Replies queue up like bytes on a socket; reading an empty queue times out.
    """

    def __init__(self, responder: Responder) -> None:
        self.responder = responder
        self.written: list[str] = []
        self.pending: deque[str] = deque()
        self.timeout_s = 1.0
        self.clears = 0
        self.closed = False

    def write(self, message: str) -> None:
        self.written.append(message)
        reply = self.responder(message)
        if reply is not None:
            self.pending.append(reply)

    def read(self) -> str:
        if not self.pending:
            raise InstrumentTimeoutError("fake: no reply")
        return self.pending.popleft()

    def clear(self) -> None:
        self.clears += 1
        self.pending.clear()

    def close(self) -> None:
        self.closed = True


def healthy_responder(overrides: dict[str, list[str | None]] | None = None) -> Responder:
    """A minimal well-behaved instrument. ``overrides`` scripts replies per command, in order;
    a ``None`` entry means "no reply" (the read will time out)."""
    scripted = {k: deque(v) for k, v in (overrides or {}).items()}
    ese = {"value": "0"}

    def respond(line: str) -> str | None:
        if scripted.get(line):
            return scripted[line].popleft()
        if line.startswith("*ESE ") and line.endswith(";*ESE?"):
            ese["value"] = line.split()[1].split(";")[0]
            return ese["value"]
        if line.endswith("*OPC?"):
            return "1"
        if line == "*IDN?":
            return "SimRF,SG-6000,SG1,1.0"
        if line == "SYST:ERR?":
            return '+0,"No error"'
        if line.endswith("?"):
            return "+1.00000000000E+00"
        return None

    return respond
