"""Harness behaviour when instruments misbehave in the middle of a test.

The invariant checked everywhere: the harness does not crash, and every
result it returns is either ERROR or a value that agrees with a clean
measurement of the same unit. A fault must never turn into a wrong PASS.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from rftest.datalog import DataLog, RunInfo
from rftest.measurements import Station, StationConfig
from rftest.results import Status, TestResult
from rftest.sim.dut import Amplifier
from rftest.sim.instruments import SimBench
from rftest.sim.server import Fault, FaultInjector, SimStation
from rftest.spec import Band, Spec
from rftest.suite import STEP_BY_NAME, run_dut, run_step

SERIAL = "SN0300"
# Agreement expected between two clean measurements of the same unit (analyzer noise only).
TOLERANCE = {
    "gain_center": 0.1,
    "gain_band": 0.1,
    "gain_flatness": 0.1,
    "op1db": 0.2,
    "h2": 0.2,
    "h3": 0.2,
}


@pytest.fixture(scope="module")
def sim() -> Iterator[SimStation]:
    bench = SimBench.create(Amplifier.from_serial(SERIAL), seed=5, time_scale=0.0)
    with SimStation.start(bench, latency_s=0.0) as running:
        yield running


@pytest.fixture(scope="module")
def station(sim: SimStation) -> Iterator[Station]:  # type: ignore[override]
    with Station.open(
        sim.generator_server.resource_name, sim.analyzer_server.resource_name, timeout_s=0.3
    ) as opened:
        opened.prepare()
        yield opened


@pytest.fixture(scope="module")
def reference(station: Station, spec: Spec) -> dict[tuple[str, float | None], TestResult]:
    """Clean results for the unit, measured once with no faults."""
    results = run_dut(station, spec, SERIAL)
    assert all(r.status is Status.PASS for r in results)
    return {(r.test_name, r.freq_hz): r for r in results}


@pytest.fixture(autouse=True)
def _clean_faults(sim: SimStation) -> Iterator[None]:
    yield
    sim.generator_server.faults.clear()
    sim.analyzer_server.faults.clear()


def assert_no_wrong_pass(
    results: list[TestResult], reference: dict[tuple[str, float | None], TestResult]
) -> None:
    assert results, "a step must always return results"
    for r in results:
        if r.status is Status.ERROR:
            assert r.value is None
            continue
        expected = reference[(r.test_name, r.freq_hz)]
        assert r.value == pytest.approx(expected.value, abs=TOLERANCE[r.test_name]), r.describe()
        assert r.status is expected.status


def _injector(sim: SimStation, which: str) -> FaultInjector:
    server = sim.analyzer_server if which == "analyzer" else sim.generator_server
    return server.faults


STEPS = ["gain_center", "gain_sweep", "p1db", "harmonics"]


# --------------------------------------------------------------------------- transient


@pytest.mark.parametrize("step", STEPS)
@pytest.mark.parametrize("kind", [Fault.DROP, Fault.GARBAGE, Fault.TRUNCATE, Fault.OVERRANGE])
@pytest.mark.parametrize("which", ["analyzer", "generator"])
def test_single_bad_reply_mid_step_is_recovered_or_reported(
    sim: SimStation,
    station: Station,
    spec: Spec,
    reference: dict[tuple[str, float | None], TestResult],
    step: str,
    kind: Fault,
    which: str,
) -> None:
    # Hit the 4th reply of the step: past the first settings, inside the measurement.
    _injector(sim, which).inject(kind, after=3)
    results = run_step(STEP_BY_NAME[step], station, spec, SERIAL)
    assert_no_wrong_pass(results, reference)


def test_late_reply_mid_sweep_is_not_used_as_a_measurement(
    sim: SimStation,
    station: Station,
    spec: Spec,
    reference: dict[tuple[str, float | None], TestResult],
) -> None:
    sim.analyzer_server.faults.inject(Fault.DELAY, delay_s=0.45, after=20)
    results = run_step(STEP_BY_NAME["gain_sweep"], station, spec, SERIAL)
    assert_no_wrong_pass(results, reference)
    assert all(r.status is Status.PASS for r in results)  # one late reply is recoverable


# --------------------------------------------------------------------------- persistent


@pytest.mark.parametrize("kind", [Fault.DROP, Fault.GARBAGE])
def test_instrument_that_stops_answering_gives_error_then_run_continues(
    sim: SimStation,
    station: Station,
    spec: Spec,
    reference: dict[tuple[str, float | None], TestResult],
    kind: Fault,
) -> None:
    sim.analyzer_server.faults.inject(kind, count=10_000, after=5)
    broken = run_step(STEP_BY_NAME["gain_sweep"], station, spec, SERIAL)
    assert {r.status for r in broken} == {Status.ERROR}
    assert "Error" in broken[0].message

    sim.analyzer_server.faults.clear()  # the instrument recovers (e.g. power-cycled)
    after = run_step(STEP_BY_NAME["gain_center"], station, spec, SERIAL)
    assert [r.status for r in after] == [Status.PASS]
    assert_no_wrong_pass(after, reference)


# --------------------------------------------------------------------------- error queue


@pytest.mark.parametrize("step", STEPS)
def test_device_error_in_queue_mid_step_is_an_error(
    sim: SimStation, station: Station, spec: Spec, step: str
) -> None:
    sim.analyzer_server.faults.inject(Fault.QUEUE_ERROR, after=3)
    results = run_step(STEP_BY_NAME[step], station, spec, SERIAL)
    assert {r.status for r in results} == {Status.ERROR}
    assert '+201,"Input overload"' in results[0].message
    # The queue was drained while reporting, so the next step starts clean.
    assert station.analyzer.session.read_errors() == []


def test_error_left_in_queue_before_step_is_caught(
    sim: SimStation, station: Station, spec: Spec
) -> None:
    with sim.bench.generator.lock:
        sim.bench.generator.push_error(-310, "System error")
    results = run_step(STEP_BY_NAME["gain_center"], station, spec, SERIAL)
    assert results[0].status is Status.ERROR
    assert "-310" in results[0].message


# --------------------------------------------------------------------------- out of range


def test_step_needing_out_of_range_setting_is_error(station: Station, spec: Spec) -> None:
    # Moving the band to 2.6 GHz puts the 3rd harmonic at 7.8 GHz, above the
    # analyzer's 7.5 GHz range. The driver refuses that setting before sending it
    # (the first one it meets is the noise-floor reading 10 MHz above the harmonic).
    # The whole step is reported as ERROR, including H2, which was in range:
    # results are all-or-nothing per step.
    shifted = replace(spec, band=Band(2.4e9, 2.6e9, 2.8e9))
    results = run_step(STEP_BY_NAME["harmonics"], station, shifted, SERIAL)
    assert {r.status for r in results} == {Status.ERROR}
    assert "OutOfRangeError: center frequency 7.81e+09 Hz outside" in results[0].message


def test_safety_limit_stops_p1db_sweep(sim: SimStation, spec: Spec) -> None:
    config = StationConfig(max_input_dbm=-20.0)
    with Station.open(
        sim.generator_server.resource_name,
        sim.analyzer_server.resource_name,
        config,
        timeout_s=0.3,
    ) as limited:
        limited.prepare()
        results = run_dut(limited, spec, SERIAL)
        by_name = {r.test_name: r for r in results}
        assert by_name["gain_center"].status is Status.PASS  # -30 dBm is allowed
        assert by_name["op1db"].status is Status.ERROR
        assert "outside" in by_name["op1db"].message
        assert limited.generator.power_dbm() <= -20.0


def test_setting_refused_by_instrument_is_error_not_stale_measurement(
    station: Station, spec: Spec, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Driver believes the generator reaches 7 GHz (say, a different option); the
    # instrument does not and answers -222. Measuring anyway would read the
    # previous frequency's tone and could pass. The harness must report ERROR.
    monkeypatch.setattr(station.generator, "FREQ_RANGE_HZ", (9e3, 7e9))
    station.forget_settings()
    high = replace(spec, band=Band(6.1e9, 6.2e9, 6.3e9))
    results = run_step(STEP_BY_NAME["gain_center"], station, high, SERIAL)
    assert results[0].status is Status.ERROR
    assert "-222" in results[0].message


# --------------------------------------------------------------------------- fleet level


def test_fleet_continues_past_a_unit_with_instrument_trouble(
    sim: SimStation, station: Station, spec: Spec, tmp_path: Path
) -> None:
    serials = ["SN0401", "SN0402", "SN0403"]
    with DataLog(tmp_path / "f.db") as log:
        run_id = log.start_run(RunInfo("s", "0" * 64, "P", "SG", "SA"))
        for serial in serials:
            sim.bench.insert_dut(Amplifier.from_serial(serial))
            if serial == "SN0402":
                sim.analyzer_server.faults.inject(Fault.DROP, count=10_000, after=40)
            log.log_results(run_id, run_dut(station, spec, serial))
            sim.analyzer_server.faults.clear()
        stored = log.results(run_id)
    by_dut: dict[str, set[Status]] = {}
    for r in stored:
        by_dut.setdefault(r.dut_serial, set()).add(r.status)
    assert by_dut["SN0401"] == {Status.PASS}
    assert Status.ERROR in by_dut["SN0402"]
    assert by_dut["SN0403"] == {Status.PASS}
    assert len(stored) == 3 * 8  # every unit has a row for every limit
    sim.bench.insert_dut(Amplifier.from_serial(SERIAL))
