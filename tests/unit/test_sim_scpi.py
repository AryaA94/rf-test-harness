"""The SCPI engine used by the simulators."""

from __future__ import annotations

import pytest

from rftest.sim.scpi import (
    ERROR_QUEUE_SIZE,
    ErrorQueue,
    ScpiCommandError,
    ScpiInstrument,
    parse_bool,
    parse_frequency,
    parse_power,
)


class Dummy(ScpiInstrument):
    def __init__(self) -> None:
        super().__init__("Test,Dummy,0,1", time_scale=0)
        self.value = 0.0
        self.register("[SOURce:]FREQuency[:CW]", self._set, lambda: f"{self.value:g}")
        self.register("MEASure:VOLTage", getter=lambda: "1.5")

    def _set(self, args: str) -> None:
        self.value = parse_frequency(args)


@pytest.mark.parametrize(
    "line",
    ["FREQ 5", "FREQUENCY 5", "freq 5", "SOUR:FREQ 5", "SOURCE:FREQUENCY:CW 5", ":FREQ:CW 5"],
)
def test_short_long_and_optional_forms_all_match(line: str) -> None:
    dut = Dummy()
    assert dut.handle_line(line) is None
    assert dut.value == 5
    assert len(dut.errors) == 0


@pytest.mark.parametrize("line", ["FRE 5", "FREQUENC 5", "SOU:FREQ 5", "FREQ:CW:X 5"])
def test_partial_or_extra_nodes_are_undefined_headers(line: str) -> None:
    dut = Dummy()
    dut.handle_line(line)
    assert dut.errors.pop()[0] == -113


@pytest.mark.parametrize(
    ("text", "expected"),
    [("1e9", 1e9), ("1.5 GHz", 1.5e9), ("250MHZ", 250e6), ("10 kHz", 1e4), (".5", 0.5)],
)
def test_frequency_units(text: str, expected: float) -> None:
    assert parse_frequency(text) == pytest.approx(expected)


@pytest.mark.parametrize(("text", "code"), [("", -109), ("abc", -104), ("5 V", -131)])
def test_bad_numeric_parameters(text: str, code: int) -> None:
    with pytest.raises(ScpiCommandError) as info:
        parse_power(text)
    assert info.value.code == code


@pytest.mark.parametrize(("text", "expected"), [("ON", True), ("1", True), ("off", False)])
def test_booleans(text: str, expected: bool) -> None:
    assert parse_bool(text) is expected


def test_multiple_queries_on_one_line_are_joined() -> None:
    dut = Dummy()
    assert dut.handle_line("FREQ 7;FREQ?;MEAS:VOLT?") == "7;1.5"


def test_query_only_header_used_as_command_is_an_error() -> None:
    dut = Dummy()
    dut.handle_line("MEAS:VOLT 3")
    code, message = dut.errors.pop()
    assert code == -113
    assert "query only" in message


def test_error_queue_is_fifo_and_reports_no_error_when_empty() -> None:
    queue = ErrorQueue()
    queue.push(-113, "a")
    queue.push(-222, "b")
    assert queue.pop() == (-113, "a")
    assert queue.pop() == (-222, "b")
    assert queue.pop() == (0, "No error")


def test_error_queue_overflow_replaces_last_entry() -> None:
    queue = ErrorQueue()
    for i in range(ERROR_QUEUE_SIZE + 5):
        queue.push(-100, str(i))
    items = [queue.pop() for _ in range(ERROR_QUEUE_SIZE)]
    assert items[0] == (-100, "0")
    assert items[-1] == (-350, "Queue overflow")
    assert queue.pop()[0] == 0


def test_esr_reports_command_error_bit_and_clears_on_read() -> None:
    dut = Dummy()
    dut.handle_line("NOPE")
    assert dut.handle_line("*ESR?") == "32"
    assert dut.handle_line("*ESR?") == "0"


def test_cls_clears_queue() -> None:
    dut = Dummy()
    dut.handle_line("NOPE")
    dut.handle_line("*CLS")
    assert dut.handle_line("SYST:ERR?") == '+0,"No error"'


def test_overlong_line_is_rejected() -> None:
    dut = Dummy()
    dut.handle_line("FREQ " + "1" * 10_000)
    assert dut.errors.pop()[0] == -223
