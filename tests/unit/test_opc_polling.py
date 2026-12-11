"""Waiting for an overlapped operation by polling *ESR? after *OPC."""

from __future__ import annotations

import time

import pytest

from rftest.drivers.errors import InstrumentTimeoutError, ScpiErrorQueueError
from rftest.drivers.scpi import ScpiSession
from rftest.sim.scpi import ESR_OPC, ScpiInstrument
from tests.fakes import FakeTransport, healthy_responder

START = "*ESR?;INIT;*OPC"


def session(overrides: dict[str, list[str | None]]) -> tuple[ScpiSession, FakeTransport]:
    transport = FakeTransport(healthy_responder(overrides))
    transport.timeout_s = 0.05
    return ScpiSession(transport, "sa"), transport


def test_returns_when_the_opc_bit_is_set() -> None:
    s, t = session({START: ["0"], "*ESR?": ["0", "0", "1"]})
    s.run_polled("INIT", deadline_s=1.0)
    assert t.written[0] == START  # clear, start and arm in one line
    assert t.written.count("*ESR?") == 3
    assert t.written[-1] == "SYST:ERR?"  # error queue checked once complete
    assert s.stats.polls == 3
    assert s.stats.poll_fallbacks == 0


def test_never_writes_twice_without_reading() -> None:
    """Back-to-back small writes stall under Nagle + delayed ACK."""
    s, t = session({START: ["0"], "*ESR?": ["0", "1"]})
    s.run_polled("INIT", deadline_s=1.0)
    assert all("?" in w for w in t.written)  # every write expects a reply


def test_error_bits_raise_with_the_queued_errors() -> None:
    s, _ = session(
        {
            START: ["0"],
            "*ESR?": ["16"],  # execution error
            "SYST:ERR?": ['-222,"Data out of range"', '+0,"No error"'],
        }
    )
    with pytest.raises(ScpiErrorQueueError, match="-222"):
        s.run_polled("INIT", deadline_s=1.0)


def test_deadline_raises_timeout() -> None:
    s, _ = session({START: ["0"], "*ESR?": ["0"] * 1000})
    start = time.monotonic()
    with pytest.raises(InstrumentTimeoutError, match="not complete after"):
        s.run_polled("INIT", deadline_s=0.05, max_interval_s=0.005)
    assert time.monotonic() - start < 0.5


@pytest.mark.parametrize("bad_reply", [None, "garbage", "300", "+1.0E+00"])
def test_lost_or_bad_poll_falls_back_to_opc_query(bad_reply: str | None) -> None:
    """A lost *ESR? reply may have taken the OPC bit with it: ask *OPC? instead."""
    s, t = session({START: ["0"], "*ESR?": ["0", bad_reply]})
    s.run_polled("INIT", deadline_s=1.0)
    assert s.stats.poll_fallbacks == 1
    assert s.stats.resyncs == 1
    assert t.written[-2:] == ["*OPC?", "SYST:ERR?"]


def test_lost_start_reply_is_retried() -> None:
    s, t = session({START: [None, "0"], "*ESR?": ["1"]})
    s.run_polled("INIT", deadline_s=1.0)
    assert t.written.count(START) == 2
    assert s.stats.retries == 1


# -- the simulator's side: *OPC arms the register instead of blocking ----------------


def test_sim_opc_sets_the_esr_bit_only_when_idle() -> None:
    inst = ScpiInstrument("SimRF,X,1,1", time_scale=1.0)
    inst.start_operation(0.05)
    start = time.monotonic()
    assert inst.handle_line("*OPC") is None
    assert time.monotonic() - start < 0.02  # did not block
    assert int(inst.handle_line("*ESR?") or "") & ESR_OPC == 0
    time.sleep(0.06)
    assert int(inst.handle_line("*ESR?") or "") & ESR_OPC
    assert inst.handle_line("*ESR?") == "0"  # reading cleared it


def test_sim_cls_cancels_a_pending_opc() -> None:
    inst = ScpiInstrument("SimRF,X,1,1", time_scale=1.0)
    inst.start_operation(0.01)
    inst.handle_line("*OPC;*CLS")
    time.sleep(0.02)
    assert inst.handle_line("*ESR?") == "0"
