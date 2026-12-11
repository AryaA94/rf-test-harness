"""TCP servers that expose the simulated instruments as raw SCPI sockets.

Each instrument listens on its own port, like a LAN instrument on port 5025.
Commands and responses are ASCII lines terminated by ``\\n``.

The :class:`FaultInjector` lets tests break the link on purpose: drop a
response (the client times out), delay it, or replace it with garbage.
"""

from __future__ import annotations

import argparse
import contextlib
import enum
import logging
import socket
import socketserver
import threading
import time
from collections import deque
from dataclasses import dataclass

from rftest.sim.dut import Amplifier, DutFault
from rftest.sim.instruments import SIM_INPUT_CABLE, SIM_OUTPUT_CABLE, SimBench
from rftest.sim.rf import NO_CABLE
from rftest.sim.scpi import ScpiInstrument

log = logging.getLogger(__name__)


class Fault(enum.Enum):
    DROP = "drop"  # never send the response
    DELAY = "delay"  # send it late
    GARBAGE = "garbage"  # send unparseable bytes instead
    TRUNCATE = "truncate"  # send only the first half of the response
    OVERRANGE = "overrange"  # send the SCPI "not a number" value 9.91E37
    QUEUE_ERROR = "queue_error"  # send the reply, but put a device error in the error queue


# Device-specific error used by QUEUE_ERROR (positive codes are instrument-defined in SCPI).
INJECTED_DEVICE_ERROR = (201, "Input overload")


@dataclass(frozen=True)
class _PendingFault:
    kind: Fault | None  # None: let this reply through unchanged
    delay_s: float


@dataclass(frozen=True)
class FaultAction:
    text: str | None  # what to send; None sends nothing
    delay_s: float = 0.0
    push_error: bool = False


class FaultInjector:
    """Queue of faults applied, in order, to the next responses the server sends."""

    def __init__(self) -> None:
        self._pending: deque[_PendingFault] = deque()
        self._lock = threading.Lock()

    def inject(self, kind: Fault, count: int = 1, delay_s: float = 0.0, after: int = 0) -> None:
        """Apply ``kind`` to ``count`` replies, after letting ``after`` replies through."""
        with self._lock:
            self._pending.extend(_PendingFault(None, 0.0) for _ in range(after))
            self._pending.extend(_PendingFault(kind, delay_s) for _ in range(count))

    def clear(self) -> None:
        with self._lock:
            self._pending.clear()

    @property
    def pending(self) -> int:
        with self._lock:
            return len(self._pending)

    def apply(self, response: str) -> FaultAction:
        """Decide what to do with the next reply."""
        with self._lock:
            fault = self._pending.popleft() if self._pending else None
        kind = fault.kind if fault else None
        if kind is None:
            return FaultAction(response)
        if kind is Fault.DROP:
            return FaultAction(None)
        if kind is Fault.DELAY:
            return FaultAction(response, delay_s=fault.delay_s if fault else 0.0)
        if kind is Fault.GARBAGE:
            return FaultAction("#\x15?ERR\xff")
        if kind is Fault.TRUNCATE:
            return FaultAction(response[: max(1, len(response) // 2)])
        if kind is Fault.QUEUE_ERROR:
            return FaultAction(response, push_error=True)
        return FaultAction("9.91E+37")


class _Handler(socketserver.StreamRequestHandler):
    server: _TcpServer

    def handle(self) -> None:
        owner = self.server.owner
        owner.track(self.connection)
        try:
            for raw in self.rfile:
                line = raw.decode("ascii", errors="replace").strip()
                if not line:
                    continue
                response = owner.instrument.handle_line(line)
                if response is None:
                    continue
                action = owner.faults.apply(response)
                if action.push_error:
                    with owner.instrument.lock:
                        owner.instrument.push_error(*INJECTED_DEVICE_ERROR)
                time.sleep(owner.latency_s + action.delay_s)
                if action.text is not None:
                    self.wfile.write((action.text + "\n").encode("ascii", errors="replace"))
        except (ConnectionError, OSError):
            pass  # client went away; nothing to clean up beyond the socket itself
        finally:
            owner.untrack(self.connection)


class _TcpServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address: tuple[str, int], owner: InstrumentServer) -> None:
        self.owner = owner
        super().__init__(address, _Handler)


class InstrumentServer:
    """Serve one simulated instrument on a TCP port in a background thread.

    Use port 0 to let the OS pick a free port (what the tests do), then read
    :attr:`port` or :attr:`resource_name`.
    """

    def __init__(
        self,
        instrument: ScpiInstrument,
        host: str = "127.0.0.1",
        port: int = 0,
        latency_s: float = 0.0005,
    ) -> None:
        self.instrument = instrument
        self.faults = FaultInjector()
        self.latency_s = latency_s
        self._server = _TcpServer((host, port), self)
        self._thread: threading.Thread | None = None
        self._connections: set[socket.socket] = set()
        self._conn_lock = threading.Lock()

    @property
    def host(self) -> str:
        return str(self._server.server_address[0])

    @property
    def port(self) -> int:
        return int(self._server.server_address[1])

    @property
    def resource_name(self) -> str:
        return f"TCPIP0::{self.host}::{self.port}::SOCKET"

    def track(self, conn: socket.socket) -> None:
        with self._conn_lock:
            self._connections.add(conn)

    def untrack(self, conn: socket.socket) -> None:
        with self._conn_lock:
            self._connections.discard(conn)

    def start(self) -> InstrumentServer:
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.05},
            name=f"sim-{self.port}",
            daemon=True,
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        with self._conn_lock:
            for conn in list(self._connections):
                with contextlib.suppress(OSError):
                    conn.shutdown(socket.SHUT_RDWR)
        self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def __enter__(self) -> InstrumentServer:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()


@dataclass
class SimStation:
    """A simulated bench with both instruments served on TCP ports."""

    bench: SimBench
    generator_server: InstrumentServer
    analyzer_server: InstrumentServer

    @classmethod
    def start(
        cls,
        bench: SimBench,
        host: str = "127.0.0.1",
        generator_port: int = 0,
        analyzer_port: int = 0,
        latency_s: float = 0.0005,
    ) -> SimStation:
        generator = InstrumentServer(bench.generator, host, generator_port, latency_s).start()
        try:
            analyzer = InstrumentServer(bench.analyzer, host, analyzer_port, latency_s).start()
        except Exception:
            generator.stop()
            raise
        return cls(bench, generator, analyzer)

    def stop(self) -> None:
        self.generator_server.stop()
        self.analyzer_server.stop()

    def __enter__(self) -> SimStation:
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()


def main(argv: list[str] | None = None) -> None:
    """Run the simulated bench until interrupted (``rftest-sim``)."""
    parser = argparse.ArgumentParser(description="Serve simulated SCPI instruments over TCP.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--generator-port", type=int, default=5025)
    parser.add_argument("--analyzer-port", type=int, default=5026)
    parser.add_argument("--seed", type=int, default=0, help="analyzer noise seed")
    parser.add_argument(
        "--time-scale", type=float, default=1.0, help="multiply simulated delays (0 = none)"
    )
    parser.add_argument(
        "--serial", help="put a simulated amplifier with this serial in the fixture (default: thru)"
    )
    parser.add_argument("--lot-seed", type=int, default=0)
    parser.add_argument(
        "--cables",
        action="store_true",
        help="add frequency-dependent cable loss (calibration: cal/sim_cables.csv)",
    )
    parser.add_argument(
        "--fault",
        action="append",
        default=[],
        choices=[f.value for f in DutFault],
        help="inject a DUT fault (repeatable)",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    dut = None
    if args.serial:
        faults = frozenset(DutFault(f) for f in args.fault)
        dut = Amplifier.from_serial(args.serial, args.lot_seed, faults)
    cables = (SIM_INPUT_CABLE, SIM_OUTPUT_CABLE) if args.cables else (NO_CABLE, NO_CABLE)
    bench = SimBench.create(dut, args.seed, args.time_scale, *cables)
    with SimStation.start(bench, args.host, args.generator_port, args.analyzer_port) as station:
        log.info("signal generator : %s", station.generator_server.resource_name)
        log.info("spectrum analyzer: %s", station.analyzer_server.resource_name)
        log.info("Ctrl-C to stop")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            log.info("stopping")


if __name__ == "__main__":
    main()
