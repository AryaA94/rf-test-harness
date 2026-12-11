"""A small SCPI command engine used by the simulated instruments.

Supports the parts of SCPI-1999 that the harness relies on:

* headers with short and long forms (``FREQ`` / ``FREQUENCY``), case-insensitive,
* optional nodes written in brackets (``[SOURce:]FREQuency[:CW]``),
* queries (``?`` suffix), several commands per line separated by ``;``,
* numeric parameters with unit suffixes (``1.5 GHz``, ``-10 dBm``),
* the standard error queue (``SYST:ERR?``) and the event status register (``*ESR?``),
* overlapped operations that complete later, with ``*OPC?`` and ``*WAI``.

Simplification: every command in a ``;``-separated line is treated as an
absolute path. Real SCPI parsers keep the previous command's path as context.
"""

from __future__ import annotations

import re
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

# Standard SCPI error codes used by the simulators (SCPI-1999 vol. 2, ch. 21).
NO_ERROR = (0, "No error")
COMMAND_ERROR = (-100, "Command error")
SYNTAX_ERROR = (-102, "Syntax error")
DATA_TYPE_ERROR = (-104, "Data type error")
PARAMETER_NOT_ALLOWED = (-108, "Parameter not allowed")
MISSING_PARAMETER = (-109, "Missing parameter")
UNDEFINED_HEADER = (-113, "Undefined header")
INVALID_SUFFIX = (-131, "Invalid suffix")
SETTINGS_CONFLICT = (-221, "Settings conflict")
DATA_OUT_OF_RANGE = (-222, "Data out of range")
TOO_MUCH_DATA = (-223, "Too much data")
ILLEGAL_PARAMETER_VALUE = (-224, "Illegal parameter value")
DATA_STALE = (-230, "Data corrupt or stale")
QUEUE_OVERFLOW = (-350, "Queue overflow")

# Event status register bits (IEEE 488.2).
ESR_OPC = 1 << 0
ESR_QUERY_ERROR = 1 << 2
ESR_DEVICE_ERROR = 1 << 3
ESR_EXECUTION_ERROR = 1 << 4
ESR_COMMAND_ERROR = 1 << 5

ERROR_QUEUE_SIZE = 10


class ScpiCommandError(Exception):
    """Raised by a command handler; the engine turns it into an error-queue entry."""

    def __init__(self, error: tuple[int, str], detail: str = "") -> None:
        self.code, self.message = error
        if detail:
            self.message = f"{self.message};{detail}"
        super().__init__(f"{self.code},{self.message}")


class ErrorQueue:
    """FIFO error queue. When full, the newest entry is replaced by -350 Queue overflow."""

    def __init__(self, size: int = ERROR_QUEUE_SIZE) -> None:
        self._size = size
        self._items: deque[tuple[int, str]] = deque()

    def push(self, code: int, message: str) -> None:
        if len(self._items) < self._size:
            self._items.append((code, message))
        elif self._items[-1][0] != QUEUE_OVERFLOW[0]:
            self._items[-1] = QUEUE_OVERFLOW

    def pop(self) -> tuple[int, str]:
        return self._items.popleft() if self._items else NO_ERROR

    def clear(self) -> None:
        self._items.clear()

    def __len__(self) -> int:
        return len(self._items)


# --------------------------------------------------------------------------- headers


@dataclass(frozen=True)
class _Node:
    short: str
    long: str
    optional: bool

    def matches(self, token: str) -> bool:
        token = token.upper()
        return token in (self.short, self.long)


_NODE_RE = re.compile(r"\[:?([A-Za-z0-9*]+):?\]|:?([A-Za-z0-9*]+)")


def _parse_pattern(pattern: str) -> tuple[_Node, ...]:
    """Turn ``[SOURce:]FREQuency[:CW]`` into a tuple of nodes.

    The short form of a node is its upper-case letters (``SOUR`` for ``SOURce``),
    plus any trailing digits; the long form is the whole word.
    """
    nodes = []
    for match in _NODE_RE.finditer(pattern):
        word = match.group(1) or match.group(2)
        optional = match.group(1) is not None
        digits = re.search(r"\d+$", word)
        suffix = digits.group(0) if digits else ""
        short = "".join(c for c in word if c.isupper() or c == "*") + suffix
        nodes.append(_Node(short=short or word.upper(), long=word.upper(), optional=optional))
    return tuple(nodes)


def _match(nodes: tuple[_Node, ...], tokens: list[str]) -> bool:
    if not nodes:
        return not tokens
    head, rest = nodes[0], nodes[1:]
    if tokens and head.matches(tokens[0]) and _match(rest, tokens[1:]):
        return True
    return head.optional and _match(rest, tokens)


# --------------------------------------------------------------------------- parameters

_FREQ_UNITS = {"HZ": 1.0, "KHZ": 1e3, "MHZ": 1e6, "GHZ": 1e9}
_POWER_UNITS = {"DBM": 1.0}
_TIME_UNITS = {"S": 1.0, "MS": 1e-3, "US": 1e-6}
_NUMBER_RE = re.compile(r"^\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)\s*([A-Za-z]*)\s*$")


def parse_number(text: str, units: dict[str, float] | None = None) -> float:
    """Parse a SCPI numeric parameter with an optional unit suffix."""
    if not text.strip():
        raise ScpiCommandError(MISSING_PARAMETER)
    match = _NUMBER_RE.match(text)
    if not match:
        raise ScpiCommandError(DATA_TYPE_ERROR, repr(text))
    value = float(match.group(1))
    suffix = match.group(2).upper()
    if suffix:
        if units is None or suffix not in units:
            raise ScpiCommandError(INVALID_SUFFIX, suffix)
        value *= units[suffix]
    return value


def parse_frequency(text: str) -> float:
    return parse_number(text, _FREQ_UNITS)


def parse_power(text: str) -> float:
    return parse_number(text, _POWER_UNITS)


def parse_time(text: str) -> float:
    return parse_number(text, _TIME_UNITS)


def parse_bool(text: str) -> bool:
    token = text.strip().upper()
    if not token:
        raise ScpiCommandError(MISSING_PARAMETER)
    if token in ("ON", "1"):
        return True
    if token in ("OFF", "0"):
        return False
    raise ScpiCommandError(ILLEGAL_PARAMETER_VALUE, text.strip())


def check_range(value: float, low: float, high: float) -> float:
    if not low <= value <= high:
        raise ScpiCommandError(DATA_OUT_OF_RANGE, f"{value:g} not in [{low:g}, {high:g}]")
    return value


def format_number(value: float) -> str:
    """Format like most instruments do: scientific notation, 12 significant digits."""
    return f"{value:+.11E}"


# --------------------------------------------------------------------------- engine

Setter = Callable[[str], None]
Getter = Callable[[], str]


@dataclass(frozen=True)
class _Command:
    pattern: str
    nodes: tuple[_Node, ...]
    setter: Setter | None
    getter: Getter | None


class ScpiInstrument:
    """Base class for a simulated SCPI instrument.

    Subclasses register commands in ``__init__`` and override ``reset``.
    ``handle_line`` is the single entry point used by the TCP server; it is
    thread-safe and returns the response text, or ``None`` when the line held
    no queries.
    """

    MAX_LINE_LENGTH = 4096

    def __init__(self, idn: str, time_scale: float = 1.0) -> None:
        self.idn = idn
        self.time_scale = time_scale
        self.errors = ErrorQueue()
        self.esr = 0
        self.ese = 0
        self._busy_until = 0.0
        self._opc_armed = False
        self._commands: list[_Command] = []
        self.lock = threading.RLock()
        self._register_common()

    # -- registration ---------------------------------------------------------------

    def register(
        self, pattern: str, setter: Setter | None = None, getter: Getter | None = None
    ) -> None:
        self._commands.append(_Command(pattern, _parse_pattern(pattern), setter, getter))

    def _register_common(self) -> None:
        self.register("*IDN", getter=lambda: self.idn)
        self.register("*RST", setter=self._no_args(self._do_reset))
        self.register("*CLS", setter=self._no_args(self._do_cls))
        self.register("*OPC", setter=self._no_args(self._do_opc), getter=self._query_opc)
        self.register("*WAI", setter=self._no_args(self.wait_until_idle))
        self.register("*ESR", getter=self._query_esr)
        self.register("*ESE", setter=self._set_ese, getter=lambda: str(self.ese))
        self.register("SYSTem:ERRor[:NEXT]", getter=self._query_error)
        self.register("SYSTem:ERRor:COUNt", getter=lambda: str(len(self.errors)))

    @staticmethod
    def _no_args(func: Callable[[], None]) -> Setter:
        def setter(args: str) -> None:
            if args.strip():
                raise ScpiCommandError(PARAMETER_NOT_ALLOWED, args.strip())
            func()

        return setter

    # -- timing ---------------------------------------------------------------------

    def sleep(self, seconds: float) -> None:
        """Model processing time, scaled so test runs can go faster than real time."""
        if seconds > 0 and self.time_scale > 0:
            time.sleep(seconds * self.time_scale)

    def start_operation(self, duration_s: float) -> None:
        """Mark the instrument busy (an overlapped operation) for ``duration_s``."""
        end = time.monotonic() + duration_s * self.time_scale
        self._busy_until = max(self._busy_until, end)

    def operation_complete(self) -> bool:
        return time.monotonic() >= self._busy_until

    def wait_until_idle(self) -> None:
        remaining = self._busy_until - time.monotonic()
        if remaining > 0:
            time.sleep(remaining)

    # -- common commands ------------------------------------------------------------

    def reset(self) -> None:
        """Return instrument settings to defaults. Subclasses extend this."""

    def _do_reset(self) -> None:
        self._busy_until = 0.0
        self._opc_armed = False
        self.reset()

    def _do_cls(self) -> None:
        self.errors.clear()
        self.esr = 0
        self._opc_armed = False  # IEEE 488.2: *CLS cancels a pending *OPC

    def _do_opc(self) -> None:
        """``*OPC`` does not block: it arms the OPC bit of the event status
        register, which is set once every pending operation has finished."""
        self._opc_armed = True

    def _update_opc(self) -> None:
        if self._opc_armed and self.operation_complete():
            self.esr |= ESR_OPC
            self._opc_armed = False

    def _query_opc(self) -> str:
        self.wait_until_idle()
        return "1"

    def _set_ese(self, args: str) -> None:
        self.ese = int(check_range(parse_number(args), 0, 255))

    def _query_esr(self) -> str:
        self._update_opc()
        value, self.esr = self.esr, 0
        return str(value)

    def _query_error(self) -> str:
        code, message = self.errors.pop()
        return f'{code:+d},"{message}"'

    def push_error(self, code: int, message: str) -> None:
        self.errors.push(code, message)
        if -199 <= code <= -100:
            self.esr |= ESR_COMMAND_ERROR
        elif -299 <= code <= -200:
            self.esr |= ESR_EXECUTION_ERROR
        elif -499 <= code <= -400:
            self.esr |= ESR_QUERY_ERROR
        else:
            self.esr |= ESR_DEVICE_ERROR

    # -- dispatch -------------------------------------------------------------------

    def handle_line(self, line: str) -> str | None:
        with self.lock:
            if len(line) > self.MAX_LINE_LENGTH:
                self.push_error(*TOO_MUCH_DATA)
                return None
            responses = []
            for unit in line.split(";"):
                unit = unit.strip()
                if not unit:
                    continue
                try:
                    response = self._execute(unit)
                except ScpiCommandError as exc:
                    self.push_error(exc.code, exc.message)
                    continue
                if response is not None:
                    responses.append(response)
            return ";".join(responses) if responses else None

    def _execute(self, unit: str) -> str | None:
        header, _, args = unit.partition(" ")
        if not header or any(c in header for c in "\"'"):
            raise ScpiCommandError(SYNTAX_ERROR, unit)
        is_query = header.endswith("?")
        header = header.rstrip("?")
        tokens = header.lstrip(":").split(":")
        if any(not t for t in tokens):
            raise ScpiCommandError(SYNTAX_ERROR, unit)
        # Numeric suffix on a node, e.g. MARK1 -> MARK; only suffix 1 is supported.
        tokens = [re.sub(r"(?<=[A-Za-z])1$", "", t) for t in tokens]
        for command in self._commands:
            if _match(command.nodes, tokens):
                if is_query:
                    if command.getter is None:
                        raise ScpiCommandError(UNDEFINED_HEADER, f"{header}? (no query form)")
                    if args.strip():
                        raise ScpiCommandError(PARAMETER_NOT_ALLOWED, args.strip())
                    return command.getter()
                if command.setter is None:
                    raise ScpiCommandError(UNDEFINED_HEADER, f"{header} (query only)")
                command.setter(args)
                return None
        raise ScpiCommandError(UNDEFINED_HEADER, header)
