"""TestResult evaluation and the step runner's no-silent-pass guarantees."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from rftest.drivers import InstrumentTimeoutError
from rftest.measurements import MeasurementError, Station
from rftest.results import Status, TestResult
from rftest.spec import Limit, Spec, load_spec
from rftest.suite import Step, dut_passed, run_step

SPEC = load_spec(Path(__file__).resolve().parents[2] / "specs" / "amplifier.yaml")
LIMIT = Limit("gain_center", "dB", 19.0, 21.0)


class StubStation:
    """Stands in for a Station; run_step only calls forget_settings on it."""

    def __init__(self) -> None:
        self.forgotten = 0

    def forget_settings(self) -> None:
        self.forgotten += 1


def _run(step: Step) -> tuple[list[TestResult], StubStation]:
    station = StubStation()
    return run_step(step, station, SPEC, "SN1"), station  # type: ignore[arg-type]


def test_evaluate_pass_and_fail() -> None:
    ok = TestResult.evaluate("SN1", LIMIT, 20.0)
    bad = TestResult.evaluate("SN1", LIMIT, 18.0)
    assert (ok.status, ok.margin) == (Status.PASS, 1.0)
    assert (bad.status, bad.margin) == (Status.FAIL, -1.0)


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_non_finite_value_is_error_not_pass(value: float) -> None:
    result = TestResult.evaluate("SN1", LIMIT, value)
    assert result.status is Status.ERROR
    assert result.value is None


def test_describe_and_label() -> None:
    result = TestResult.evaluate("SN1", Limit("gain_band", "dB", 18.5, 21.5, 1.8e9), 20.0)
    assert result.label == "gain_band@1800MHz"
    assert "PASS 20.000 dB" in result.describe()
    assert "ERROR (boom)" in TestResult.error("SN1", LIMIT, "boom").describe()


@pytest.mark.parametrize(
    "exc", [InstrumentTimeoutError("no reply"), MeasurementError("no tone at 2000 MHz")]
)
def test_step_error_gives_error_for_every_declared_limit(exc: Exception) -> None:
    def explode(station: Station, spec: Spec) -> list[tuple[Limit, float, str]]:
        raise exc

    two = [LIMIT, Limit("other", "dB", 0, 1)]
    results, station = _run(Step("x", lambda s: two, explode))
    assert [r.status for r in results] == [Status.ERROR, Status.ERROR]
    assert type(exc).__name__ in results[0].message
    assert station.forgotten == 1


def test_value_missing_from_step_is_error() -> None:
    other = Limit("other", "dB", 0, 1)
    step = Step("x", lambda s: [LIMIT, other], lambda st, sp: [(LIMIT, 20.0, "")])
    results, _ = _run(step)
    assert [r.status for r in results] == [Status.PASS, Status.ERROR]
    assert results[1].message == "step produced no value"


def test_harness_bug_is_not_swallowed() -> None:
    def buggy(station: Station, spec: Spec) -> list[tuple[Limit, float, str]]:
        return [(LIMIT, 1 / 0, "")]

    with pytest.raises(ZeroDivisionError):
        _run(Step("x", lambda s: [LIMIT], buggy))


def test_dut_passed_needs_results_and_all_pass() -> None:
    ok = TestResult.evaluate("SN1", LIMIT, 20.0)
    assert dut_passed([ok])
    assert not dut_passed([])
    assert not dut_passed([ok, TestResult.error("SN1", LIMIT, "x")])
