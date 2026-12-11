"""Fleet planning, a small end-to-end fleet run, plots and the CLI."""

from __future__ import annotations

from pathlib import Path

import pytest

from rftest.cli import main
from rftest.datalog import DataLog
from rftest.fleet import FleetConfig, FleetPlan, plan_fleet, run_fleet
from rftest.plots import histogram_png, save_histograms
from rftest.sim.dut import Amplifier, DutFault
from rftest.sim.instruments import SimBench
from rftest.sim.server import SimStation
from rftest.spec import Spec
from rftest.stats import dut_summaries, parameter_stats

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def test_plan_is_deterministic_and_seeded() -> None:
    config = FleetConfig(units=300, lot_seed=4, fault_rate=0.1)
    assert plan_fleet(config) == plan_fleet(config)
    assert plan_fleet(config) != plan_fleet(FleetConfig(units=300, lot_seed=5, fault_rate=0.1))
    plan = plan_fleet(config)
    assert plan.serials[0] == "SN0001"
    assert plan.serials[-1] == "SN0300"
    # 10 % of 300 units: binomial, so allow a wide band rather than an exact count.
    assert 15 <= len(plan.faults) <= 45


@pytest.mark.parametrize(("rate", "expected"), [(0.0, 0), (1.0, 20)])
def test_fault_rate_extremes(rate: float, expected: int) -> None:
    assert len(plan_fleet(FleetConfig(units=20, fault_rate=rate)).faults) == expected


def test_config_validation() -> None:
    with pytest.raises(ValueError, match="units"):
        FleetConfig(units=0)
    with pytest.raises(ValueError, match="fault_rate"):
        FleetConfig(fault_rate=1.5)


def test_plan_notes_round_trip() -> None:
    plan = plan_fleet(FleetConfig(units=50, fault_rate=0.3, lot_seed=2))
    injected = FleetPlan.injected_from_notes(plan.to_json())
    assert set(injected) == set(plan.faults)
    assert FleetPlan.injected_from_notes("not json") == {}


def test_small_fleet_catches_every_injected_fault(tmp_path: Path, spec: Spec) -> None:
    config = FleetConfig(units=12, lot_seed=11, fault_rate=0.4)
    result = run_fleet(config, spec, tmp_path / "fleet.db")
    assert result.plan.faults, "seed chosen so that some faults are injected"
    failing = {d.serial for d in dut_summaries(result.results) if not d.passed}
    assert set(result.plan.faults) <= failing
    with DataLog(tmp_path / "fleet.db") as log:
        assert log.results(result.run_id) == result.results
        assert log.run(result.run_id)["finished_at"] is not None


def test_histograms_are_pngs(tmp_path: Path, spec: Spec) -> None:
    result = run_fleet(FleetConfig(units=6, fault_rate=0.0), spec, tmp_path / "f.db")
    params = parameter_stats(result.results)
    assert histogram_png(params[0]).startswith(PNG_MAGIC)
    paths = save_histograms(params, tmp_path / "plots")
    assert len(paths) == len(params) == 8
    assert all(p.read_bytes().startswith(PNG_MAGIC) for p in paths)


def test_cli_fleet_and_stats(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "cli.db"
    spec_path = Path(__file__).resolve().parents[2] / "specs" / "amplifier.yaml"
    args = ["--units", "5", "--fault-rate", "0", "--db", str(db), "--spec", str(spec_path)]
    assert main(["fleet", *args]) == 0
    out = capsys.readouterr().out
    assert "overall yield 100.0%" in out
    assert main(["stats", "--db", str(db), "--plots", str(tmp_path / "p")]) == 0
    assert "8 histograms written" in capsys.readouterr().out


@pytest.mark.parametrize(("faults", "code"), [(frozenset(), 0), (frozenset({DutFault.DEAD}), 1)])
def test_cli_run_exit_code_follows_dut_result(
    tmp_path: Path, faults: frozenset[DutFault], code: int, capsys: pytest.CaptureFixture[str]
) -> None:
    spec_path = Path(__file__).resolve().parents[2] / "specs" / "amplifier.yaml"
    bench = SimBench.create(Amplifier.from_serial("SN0500", faults=faults), time_scale=0.0)
    with SimStation.start(bench, latency_s=0.0) as sim:
        args = [
            "run",
            "--dut",
            "SN0500",
            "--spec",
            str(spec_path),
            "--db",
            str(tmp_path / "r.db"),
            "--generator",
            sim.generator_server.resource_name,
            "--analyzer",
            sim.analyzer_server.resource_name,
        ]
        assert main(args) == code
    assert ("SN0500: PASS" in capsys.readouterr().out) is (code == 0)
