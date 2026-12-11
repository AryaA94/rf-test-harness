"""Sweeps completed by polling *ESR? give the same results as blocking *OPC? waits,
and link faults during polling never turn into a wrong pass."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from rftest.measurements import Station, StationConfig
from rftest.results import Status, TestResult
from rftest.sim.dut import Amplifier
from rftest.sim.instruments import SimBench
from rftest.sim.server import Fault, SimStation
from rftest.spec import Spec
from rftest.suite import STEP_BY_NAME, run_dut, run_step

SERIAL = "SN0077"
TOLERANCE = {"gain_center": 0.1, "gain_band": 0.1, "gain_flatness": 0.1, "op1db": 0.2}
TOLERANCE |= {"h2": 0.2, "h3": 0.2}


def open_station(sim: SimStation, poll: bool) -> Station:
    return Station.open(
        sim.generator_server.resource_name,
        sim.analyzer_server.resource_name,
        StationConfig(poll_sweeps=poll),
        timeout_s=0.3,
    )


@pytest.fixture(scope="module")
def sim() -> Iterator[SimStation]:
    # Nominal sweep times scaled by 0.1, so a sweep takes ~2.5 ms and needs several polls.
    bench = SimBench.create(Amplifier.from_serial(SERIAL), seed=9, time_scale=0.1)
    with SimStation.start(bench, latency_s=0.0) as running:
        yield running


@pytest.fixture(scope="module")
def reference(sim: SimStation, spec: Spec) -> dict[tuple[str, float | None], TestResult]:
    with open_station(sim, poll=False) as station:
        station.prepare()
        results = run_dut(station, spec, SERIAL)
    return {(r.test_name, r.freq_hz): r for r in results}


@pytest.fixture
def polled(sim: SimStation) -> Iterator[Station]:
    with open_station(sim, poll=True) as station:
        station.prepare()
        yield station
    sim.analyzer_server.faults.clear()


def check(results: list[TestResult], reference: dict[tuple[str, float | None], TestResult]) -> None:
    assert results
    for r in results:
        if r.status is Status.ERROR:
            continue
        ref = reference[(r.test_name, r.freq_hz)]
        assert r.value == pytest.approx(ref.value, abs=TOLERANCE[r.test_name]), r.describe()
        assert r.status is ref.status


def test_polled_run_matches_blocking_run(
    polled: Station, spec: Spec, reference: dict[tuple[str, float | None], TestResult]
) -> None:
    results = run_dut(polled, spec, SERIAL)
    assert all(r.status is Status.PASS for r in results)
    check(results, reference)
    stats = polled.analyzer.session.stats
    assert stats.polls > 0
    assert stats.poll_fallbacks == 0


@pytest.mark.parametrize("after", [0, 1, 2, 3, 4, 6, 9])
@pytest.mark.parametrize("kind", [Fault.DROP, Fault.GARBAGE, Fault.TRUNCATE])
def test_bad_reply_while_polling_is_recovered_or_reported(
    sim: SimStation,
    polled: Station,
    spec: Spec,
    reference: dict[tuple[str, float | None], TestResult],
    kind: Fault,
    after: int,
) -> None:
    sim.analyzer_server.faults.inject(kind, after=after)
    check(run_step(STEP_BY_NAME["gain_center"], polled, spec, SERIAL), reference)


def test_sweep_that_never_completes_hits_the_deadline(
    sim: SimStation, polled: Station, spec: Spec, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sim.bench.analyzer, "operation_complete", lambda: False)
    (result,) = run_step(STEP_BY_NAME["gain_center"], polled, spec, SERIAL)
    assert result.status is Status.ERROR
    assert "not complete after" in result.message
