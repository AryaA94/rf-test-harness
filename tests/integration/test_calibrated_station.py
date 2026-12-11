"""Path-loss calibration on a simulated station with frequency-dependent cables.

Measurements are compared with the DUT model's ground truth: with the
calibration applied they agree; without it they are off by the cable loss.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from rftest.calibration import LossTable, PathCalibration, load_calibration
from rftest.cli import main
from rftest.datalog import DataLog
from rftest.measurements import Station, StationConfig
from rftest.results import Status, TestResult
from rftest.sim.dut import Amplifier
from rftest.sim.instruments import SIM_INPUT_CABLE, SIM_OUTPUT_CABLE, SimBench
from rftest.sim.server import SimStation
from rftest.spec import Spec
from rftest.suite import run_dut

SERIAL = "SN0042"
SIM_CAL = Path(__file__).resolve().parents[2] / "cal" / "sim_cables.csv"
CENTER = 2e9


@pytest.fixture(scope="module")
def unit() -> Amplifier:
    return Amplifier.from_serial(SERIAL)


@pytest.fixture(scope="module")
def sim(unit: Amplifier) -> Iterator[SimStation]:
    bench = SimBench.create(unit, 7, 0.0, SIM_INPUT_CABLE, SIM_OUTPUT_CABLE)
    with SimStation.start(bench, latency_s=0.0) as running:
        yield running


def measure(sim: SimStation, spec: Spec, calibration: PathCalibration) -> dict[str, TestResult]:
    with Station.open(
        sim.generator_server.resource_name,
        sim.analyzer_server.resource_name,
        StationConfig(calibration=calibration),
        timeout_s=0.5,
    ) as station:
        station.prepare()
        results = run_dut(station, spec, SERIAL)
    return {
        r.test_name if r.freq_hz is None else f"{r.test_name}@{r.freq_hz:.0f}": r for r in results
    }


def test_calibrated_readings_match_the_dut_model(
    sim: SimStation, spec: Spec, unit: Amplifier
) -> None:
    r = measure(sim, spec, load_calibration(SIM_CAL))
    assert all(x.status is Status.PASS for x in r.values())
    assert r["gain_center"].value == pytest.approx(unit.small_signal_gain_db(CENTER), abs=0.1)
    assert r["op1db"].value == pytest.approx(unit.output_p1db_dbm(), abs=0.2)
    pin = spec.conditions.harmonic_pin_dbm
    assert r["h2"].value == pytest.approx(unit.harmonic_dbc(CENTER, pin, 2), abs=0.3)
    assert r["h3"].value == pytest.approx(unit.harmonic_dbc(CENTER, pin, 3), abs=0.3)


def test_without_calibration_gain_is_low_by_the_cable_loss(
    sim: SimStation, spec: Spec, unit: Amplifier
) -> None:
    r = measure(sim, spec, PathCalibration.none())
    loss = SIM_INPUT_CABLE.loss_db(CENTER) + SIM_OUTPUT_CABLE.loss_db(CENTER)
    expected = unit.small_signal_gain_db(CENTER) - loss
    assert r["gain_center"].value == pytest.approx(expected, abs=0.1)
    assert r["gain_center"].status is Status.FAIL


def test_calibration_that_misses_the_harmonics_gives_error(sim: SimStation, spec: Spec) -> None:
    full = load_calibration(SIM_CAL)
    keep = [i for i, f in enumerate(full.output.freqs_hz) if f <= 3e9]
    short = replace(
        full,
        output=LossTable(
            tuple(full.output.freqs_hz[i] for i in keep),
            tuple(full.output.losses_db[i] for i in keep),
        ),
    )
    r = measure(sim, spec, short)
    assert r["h2"].status is Status.ERROR
    assert r["h3"].status is Status.ERROR
    assert "outside the calibrated range" in r["h2"].message
    assert r["gain_center"].status is Status.PASS


def test_cli_run_applies_the_calibration_and_logs_its_hash(sim: SimStation, tmp_path: Path) -> None:
    db = tmp_path / "runs.db"
    code = main(
        [
            "run",
            "--dut",
            SERIAL,
            "--generator",
            sim.generator_server.resource_name,
            "--analyzer",
            sim.analyzer_server.resource_name,
            "--cal",
            str(SIM_CAL),
            "--db",
            str(db),
        ]
    )
    assert code == 0
    with DataLog(db) as log:
        run = log.run(log.latest_run_id())
    assert run["cal_path"] == str(SIM_CAL)
    assert run["cal_sha256"] == hashlib.sha256(SIM_CAL.read_bytes()).hexdigest()
