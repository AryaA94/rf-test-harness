"""ScpiSession logic against a scripted fake transport (no sockets)."""

from __future__ import annotations

import pytest

from rftest.drivers.errors import (
    InstrumentTimeoutError,
    MalformedResponseError,
    ScpiErrorQueueError,
)
from rftest.drivers.scpi import RetryPolicy, ScpiSession, parse_error, parse_float
from tests.fakes import FakeTransport, healthy_responder

FAST_RETRY = RetryPolicy(attempts=3, backoff_s=0.0)


def _session(overrides: dict[str, list[str | None]] | None = None) -> ScpiSession:
    return ScpiSession(FakeTransport(healthy_responder(overrides)), "fake", FAST_RETRY)


@pytest.mark.parametrize(
    ("text", "expected"),
    [("+1.50000000000E+09", 1.5e9), ("-1.00000000000E+01", -10.0), ("+0.00000000000E+00", 0)],
)
def test_parse_float_accepts_nr3(text: str, expected: float) -> None:
    assert parse_float(text, strict_nr3=True) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "abc",
        "1.5.5",
        "nan",
        "inf",
        "9.91E+37",  # SCPI not-a-number
        "+9.90000000000E+37",  # SCPI overrange
        "-1.5E",
    ],
)
def test_parse_float_rejects_non_measurements(text: str) -> None:
    with pytest.raises(MalformedResponseError):
        parse_float(text)


def test_strict_nr3_catches_truncated_reply() -> None:
    # The first half of "+1.50000000000E+09" is still a valid number, 1.5,
    # which is off by nine orders of magnitude. Only the format check catches it.
    truncated = "+1.50000000000E+09"[:9]
    assert parse_float(truncated) == 1.5
    with pytest.raises(MalformedResponseError):
        parse_float(truncated, strict_nr3=True)


def test_parse_error() -> None:
    error = parse_error('-222,"Data out of range;7e9"')
    assert (error.code, error.message) == (-222, "Data out of range;7e9")
    with pytest.raises(MalformedResponseError):
        parse_error("garbage")


def test_query_float_retries_after_malformed_reply() -> None:
    session = _session({"POW?": ["#?ERR", "-5.00000000000E+00"]})
    assert session.query_float("POW?") == -5.0
    assert session.stats.retries == 1
    assert session.stats.malformed == 1
    assert session.stats.resyncs == 1


def test_query_float_retries_after_timeout() -> None:
    session = _session({"POW?": [None, "-5.00000000000E+00"]})
    assert session.query_float("POW?") == -5.0
    assert session.stats.timeouts == 1


def test_query_gives_up_after_policy_attempts() -> None:
    session = _session({"POW?": [None, None, None, None]})
    with pytest.raises(InstrumentTimeoutError):
        session.query_float("POW?")
    assert session.stats.timeouts == 3
    assert session.stats.retries == 2


def test_out_of_plausible_range_value_is_rejected() -> None:
    session = _session({"POW?": ["+1.00000000000E+03"] * 3})
    with pytest.raises(MalformedResponseError, match="plausible"):
        session.query_float("POW?", low=-200, high=50)


def test_resync_discards_late_reply() -> None:
    """A reply that arrives after the timeout must not answer the next query."""
    transport = FakeTransport(healthy_responder())
    session = ScpiSession(transport, "fake", FAST_RETRY)
    # Simulate a late reply for an earlier query still sitting in the input.
    transport.pending.append("+9.00000000000E+00")
    transport.clear = lambda: None  # type: ignore[method-assign]  # clear() misses it
    session.resync()
    assert not transport.pending
    assert "*ESE 0;*OPC?" in transport.written


def test_timeout_with_error_in_queue_raises_queue_error_without_more_retries() -> None:
    session = _session({"CALC:MARK:Y?": [None], "SYST:ERR?": ['-230,"Data stale"']})
    with pytest.raises(ScpiErrorQueueError, match="-230"):
        session.query_float("CALC:MARK:Y?")
    assert session.stats.retries == 1


def test_read_errors_drains_queue_in_order() -> None:
    session = _session({"SYST:ERR?": ['-113,"Undefined header"', '-222,"Data out of range"']})
    errors = session.read_errors()
    assert [e.code for e in errors] == [-113, -222]


def test_check_errors_raises_with_context() -> None:
    session = _session({"SYST:ERR?": ['-113,"Undefined header"']})
    with pytest.raises(ScpiErrorQueueError, match="after FOO") as info:
        session.check_errors("after FOO")
    assert info.value.errors[0].code == -113


def test_error_queue_that_never_empties_is_bounded() -> None:
    session = _session({"SYST:ERR?": ['-100,"Command error"'] * 100})
    with pytest.raises(ScpiErrorQueueError, match="did not empty"):
        session.read_errors()


def test_command_waits_and_checks_errors() -> None:
    session = _session()
    session.command("FREQ 1e9")
    assert session.transport.written[-2:] == ["FREQ 1e9;*OPC?", "SYST:ERR?"]  # type: ignore[attr-defined]


def test_command_error_is_not_retried() -> None:
    session = _session({"SYST:ERR?": ['-222,"Data out of range"']})
    with pytest.raises(ScpiErrorQueueError):
        session.command("FREQ 1e12")
    assert session.stats.retries == 0


def test_bad_opc_reply_is_malformed() -> None:
    session = _session({"INIT;*OPC?": ["0", "0", "0"]})
    with pytest.raises(MalformedResponseError):
        session.command("INIT")


def test_wait_complete_restores_timeout() -> None:
    session = _session()
    session.transport.timeout_s = 0.3
    session.wait_complete(timeout_s=5.0)
    assert session.transport.timeout_s == 0.3


def test_write_refuses_embedded_terminator() -> None:
    with pytest.raises(ValueError, match="terminator"):
        _session().write("FREQ 1\n*RST")


def test_query_requires_question_mark() -> None:
    with pytest.raises(ValueError, match="not a query"):
        _session().query("FREQ 1")


def test_retry_policy_validates_attempts() -> None:
    with pytest.raises(ValueError, match="attempts"):
        RetryPolicy(attempts=0)
