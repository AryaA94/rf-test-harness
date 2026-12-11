"""SCPI session: the layer between raw I/O and instrument drivers.

Responsibilities:

* send commands and queries, logging every exchange at DEBUG level;
* parse responses strictly, so a corrupted or truncated reply raises
  instead of turning into a plausible number;
* wait for overlapped operations, either blocking on ``*OPC?`` or polling
  the event status register after ``*OPC``;
* drain the SCPI error queue and raise if it was not empty;
* retry idempotent operations on timeouts and malformed replies, after
  resynchronising the link so a late reply cannot be read as the answer to a
  later query.
"""

from __future__ import annotations

import logging
import math
import random
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

from rftest.drivers.errors import (
    InstrumentConnectionError,
    InstrumentError,
    InstrumentTimeoutError,
    MalformedResponseError,
    ScpiError,
    ScpiErrorQueueError,
)
from rftest.drivers.transport import Transport

log = logging.getLogger(__name__)
T = TypeVar("T")

# SCPI numeric response formats (IEEE 488.2 NR1, NR2, NR3).
_NUMERIC_RE = re.compile(r"^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$")
# The full NR3 form these instruments always use, e.g. +1.50000000000E+09.
# Requiring it catches truncated replies such as "+1.5000" that still parse.
_NR3_RE = re.compile(r"^[+-]\d\.\d+E[+-]\d+$")
_ERROR_RE = re.compile(r'^([+-]?\d+),"(.*)"$')
# SCPI uses 9.91E37 for "not a number" and 9.9E37 for +infinity / overrange.
SCPI_OVERRANGE = 9.9e37
MAX_ERROR_READS = 32
# Event status register bits (IEEE 488.2).
ESR_OPC = 0x01
ESR_ERROR_BITS = 0x04 | 0x08 | 0x10 | 0x20  # query, device, execution, command error
MAX_STALE_REPLIES = 8


def parse_float(text: str, *, strict_nr3: bool = False) -> float:
    """Parse a numeric response, rejecting anything that is not a real measurement."""
    text = text.strip()
    pattern = _NR3_RE if strict_nr3 else _NUMERIC_RE
    if not pattern.match(text):
        raise MalformedResponseError(f"not a numeric response: {text!r}")
    value = float(text)
    if not math.isfinite(value) or abs(value) >= SCPI_OVERRANGE:
        raise MalformedResponseError(f"instrument returned NaN/overrange marker: {text!r}")
    return value


def parse_int(text: str) -> int:
    text = text.strip()
    if not re.fullmatch(r"[+-]?\d+", text):
        raise MalformedResponseError(f"not an integer response: {text!r}")
    return int(text)


def parse_bool(text: str) -> bool:
    value = parse_int(text)
    if value not in (0, 1):
        raise MalformedResponseError(f"not a boolean response: {text!r}")
    return value == 1


def parse_error(text: str) -> ScpiError:
    match = _ERROR_RE.match(text.strip())
    if not match:
        raise MalformedResponseError(f"not a SYST:ERR? response: {text!r}")
    return ScpiError(int(match.group(1)), match.group(2))


@dataclass(frozen=True)
class RetryPolicy:
    """How often to retry an idempotent exchange, and how long to wait between tries."""

    attempts: int = 3
    backoff_s: float = 0.02
    retry_on: tuple[type[InstrumentError], ...] = (InstrumentTimeoutError, MalformedResponseError)

    def __post_init__(self) -> None:
        if self.attempts < 1:
            raise ValueError("attempts must be at least 1")


@dataclass
class SessionStats:
    queries: int = 0
    writes: int = 0
    retries: int = 0
    timeouts: int = 0
    malformed: int = 0
    resyncs: int = 0
    polls: int = 0
    poll_fallbacks: int = 0


class ScpiSession:
    def __init__(
        self,
        transport: Transport,
        name: str = "instrument",
        retry: RetryPolicy | None = None,
    ) -> None:
        self.transport = transport
        self.name = name
        self.retry = retry or RetryPolicy()
        self.stats = SessionStats()

    # -- raw exchanges --------------------------------------------------------------

    def write(self, command: str) -> None:
        if "\n" in command or "\r" in command:
            raise ValueError(f"command contains a line terminator: {command!r}")
        log.debug("%s -> %s", self.name, command)
        self.stats.writes += 1
        self.transport.write(command)

    def _query_once(self, command: str) -> str:
        self.write(command)
        self.stats.queries += 1
        try:
            response = self.transport.read()
        except InstrumentTimeoutError:
            self.stats.timeouts += 1
            raise
        log.debug("%s <- %s", self.name, response)
        return response.strip()

    def with_retry(self, operation: Callable[[], T], description: str) -> T:
        """Run ``operation``; on a retryable failure, resynchronise and try again."""
        for attempt in range(1, self.retry.attempts + 1):
            try:
                return operation()
            except self.retry.retry_on as exc:
                if isinstance(exc, MalformedResponseError):
                    self.stats.malformed += 1
                if attempt == self.retry.attempts:
                    log.error(
                        "%s: %s failed after %d attempts: %s", self.name, description, attempt, exc
                    )
                    raise
                log.warning(
                    "%s: %s attempt %d failed (%s); retrying", self.name, description, attempt, exc
                )
                self.stats.retries += 1
                time.sleep(self.retry.backoff_s * 2 ** (attempt - 1))
                try:
                    self.resync()
                except InstrumentConnectionError as sync_error:
                    exc.add_note(str(sync_error))
                    raise exc from sync_error
                # An instrument that rejects a query sends no reply at all, so a
                # timeout may really be an error in the queue. That is
                # deterministic: report it instead of retrying.
                errors = self.read_errors()
                if errors:
                    raise ScpiErrorQueueError(errors, f"{self.name}: {description}") from exc
        raise AssertionError("unreachable")  # pragma: no cover

    def resync(self, attempts: int = 2) -> None:
        """Bring request and response back in step after a timeout or bad reply.

        A reply that arrives after the timeout would otherwise be read as the
        answer to the next query. ``clear()`` drops what is already buffered;
        then a random token is written to the harmless ``*ESE`` register and
        read back, discarding any stale replies that come first.
        """
        self.stats.resyncs += 1
        for _ in range(attempts):
            self.transport.clear()
            token = str(random.randint(1, 255))
            self.write(f"*ESE {token};*ESE?")
            for _ in range(MAX_STALE_REPLIES):
                try:
                    reply = self.transport.read().strip()
                except (InstrumentTimeoutError, MalformedResponseError):
                    break
                if reply == token:
                    self._query_once("*ESE 0;*OPC?")
                    return
                log.debug("%s: discarded stale reply %r during resync", self.name, reply)
        raise InstrumentConnectionError(f"{self.name}: could not resynchronise the link")

    # -- typed queries --------------------------------------------------------------

    def query(self, command: str, *, retry: bool = True) -> str:
        """Send a query and return the reply. ``retry=False`` for non-idempotent queries."""
        if "?" not in command:
            raise ValueError(f"not a query: {command!r}")
        if not retry:
            return self._query_once(command)
        return self.with_retry(lambda: self._query_once(command), command)

    def query_float(
        self,
        command: str,
        *,
        low: float | None = None,
        high: float | None = None,
        strict_nr3: bool = True,
    ) -> float:
        """Query a number. Out-of-plausible-range values count as malformed and are retried."""

        def once() -> float:
            value = parse_float(self._query_once(command), strict_nr3=strict_nr3)
            if (low is not None and value < low) or (high is not None and value > high):
                raise MalformedResponseError(
                    f"{command} returned {value!r}, outside plausible range [{low}, {high}]"
                )
            return value

        return self.with_retry(once, command)

    def query_bool(self, command: str) -> bool:
        return self.with_retry(lambda: parse_bool(self._query_once(command)), command)

    # -- synchronisation and errors -------------------------------------------------

    def wait_complete(self, timeout_s: float | None = None, *, after: str = "") -> None:
        """Block until all pending operations finish (``*OPC?`` returns 1).

        ``after`` is sent on the same line, ahead of ``*OPC?``. Besides saving a
        round trip, this avoids two small writes in a row, which with Nagle's
        algorithm and delayed ACKs can stall a TCP link for ~40 ms each time.

        ``timeout_s`` should cover the longest the operation can take (e.g. a
        sweep). ``None`` keeps the normal I/O timeout, which suits settings that
        complete in milliseconds. A single fixed, generous timeout would make
        every lost reply cost that long.
        """
        previous = self.transport.timeout_s
        if timeout_s is not None:
            self.transport.timeout_s = timeout_s
        try:
            reply = self._query_once(f"{after};*OPC?" if after else "*OPC?")
        finally:
            self.transport.timeout_s = previous
        if reply != "1":
            raise MalformedResponseError(f"{self.name}: *OPC? returned {reply!r}")

    def run_polled(
        self,
        command: str,
        *,
        deadline_s: float,
        first_interval_s: float = 0.001,
        max_interval_s: float = 0.05,
    ) -> None:
        """Start an overlapped operation and wait for it by polling ``*ESR?``.

        ``command;*OPC`` arms the OPC bit of the event status register, which
        the instrument sets once the operation finishes. Each ``*ESR?`` answers
        at once, so the host never sits in a long blocking read: the I/O
        timeout stays short, the wait has a deadline the host controls, and the
        link is free between polls. Polls back off from ``first_interval_s``
        to ``max_interval_s``.

        ``*ESR?`` clears the register when read, so a reply lost in transit
        may take the OPC bit with it. After a timeout or garbled poll the link
        is resynchronised and the wait finishes with a blocking ``*OPC?``,
        which reports the instrument's actual state, within the same deadline.
        """
        deadline = time.monotonic() + deadline_s
        # One line: clear the register, start, arm. The *ESR? reply also means
        # the next write follows a read, never another write: two small writes
        # in a row can stall ~40 ms under Nagle's algorithm and delayed ACKs.
        # Safe to resend after a lost reply: restarting the operation is harmless.
        start = f"*ESR?;{command};*OPC"
        self.with_retry(lambda: parse_int(self._query_once(start)), start)
        interval = first_interval_s
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise InstrumentTimeoutError(
                    f"{self.name}: {command} not complete after {deadline_s:.3g} s"
                )
            time.sleep(min(interval, remaining))
            interval = min(interval * 2, max_interval_s)
            self.stats.polls += 1
            try:
                esr = parse_int(self._query_once("*ESR?"))
                if not 0 <= esr <= 255:
                    raise MalformedResponseError(f"*ESR? returned {esr}, not 0..255")
            except (InstrumentTimeoutError, MalformedResponseError) as exc:
                log.warning("%s: poll failed (%s); finishing with *OPC?", self.name, exc)
                self.stats.poll_fallbacks += 1
                self.resync()
                self.wait_complete(max(deadline - time.monotonic(), self.transport.timeout_s))
                self.check_errors(f"{self.name}: {command}")
                return
            if esr & ESR_ERROR_BITS:
                errors = self.read_errors()
                if errors:
                    raise ScpiErrorQueueError(errors, f"{self.name}: {command}")
            if esr & ESR_OPC:
                self.check_errors(f"{self.name}: {command}")
                return

    def read_errors(self) -> list[ScpiError]:
        """Drain the error queue. Not retried: each SYST:ERR? read removes an entry."""
        errors: list[ScpiError] = []
        for _ in range(MAX_ERROR_READS):
            error = parse_error(self._query_once("SYST:ERR?"))
            if error.code == 0:
                return errors
            errors.append(error)
        raise ScpiErrorQueueError(errors, f"{self.name}: error queue did not empty")

    def check_errors(self, context: str = "") -> None:
        errors = self.read_errors()
        if errors:
            raise ScpiErrorQueueError(errors, context or self.name)

    def command(
        self, command: str, *, idempotent: bool = True, timeout_s: float | None = None
    ) -> None:
        """Send a setting, wait for it to complete and check the error queue.

        Errors reported by the instrument (bad header, out of range...) are
        deterministic and raised at once. Timeouts and garbled ``*OPC?`` replies
        are retried when the command is idempotent, e.g. an absolute setting.
        """

        def once() -> None:
            self.wait_complete(timeout_s, after=command)
            self.check_errors(f"{self.name}: {command}")

        if idempotent:
            self.with_retry(once, command)
        else:
            once()
