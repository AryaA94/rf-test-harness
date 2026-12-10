"""Production test suite for the amplifier, parametrized over DUT serial numbers.

Run only this suite:  pytest tests/rf -v
Different units:      pytest tests/rf --serials SN0100,SN0101
Inject a fault:       pytest tests/rf --fault SN0003=excess_harmonics
"""

from __future__ import annotations

import pytest

from rftest.measurements import Station
from rftest.results import Status, TestResult
from rftest.spec import Spec
from rftest.suite import STEP_BY_NAME, run_step

pytestmark = pytest.mark.rf


def _run(step: str, station: Station, spec: Spec, dut: str, log: list[TestResult]) -> None:
    __tracebackhide__ = True  # show the limit report, not this helper's internals
    with station.rf_safe():
        results = run_step(STEP_BY_NAME[step], station, spec, dut)
    log.extend(results)
    errors = [r for r in results if r.status is Status.ERROR]
    if errors:
        # The measurement could not be made: report it as such, not as a DUT failure.
        pytest.fail("measurement error:\n" + "\n".join(r.describe() for r in errors))
    failures = [r for r in results if r.status is Status.FAIL]
    assert not failures, "out of limits:\n" + "\n".join(r.describe() for r in failures)


def test_gain_at_center(bench: Station, spec: Spec, dut: str, rf_results: list[TestResult]) -> None:
    _run("gain_center", bench, spec, dut, rf_results)


def test_gain_flatness(bench: Station, spec: Spec, dut: str, rf_results: list[TestResult]) -> None:
    _run("gain_sweep", bench, spec, dut, rf_results)


def test_p1db(bench: Station, spec: Spec, dut: str, rf_results: list[TestResult]) -> None:
    _run("p1db", bench, spec, dut, rf_results)


def test_harmonics(bench: Station, spec: Spec, dut: str, rf_results: list[TestResult]) -> None:
    _run("harmonics", bench, spec, dut, rf_results)
