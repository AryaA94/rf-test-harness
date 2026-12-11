from __future__ import annotations

from collections.abc import Iterator

import pytest

from rftest.cli import main
from rftest.measurements import Station
from rftest.repeatability import repeat_dut, repeatability
from rftest.results import Status
from rftest.sim.dut import Amplifier
from rftest.sim.instruments import SimBench
from rftest.sim.server import SimStation
from rftest.spec import Spec

SERIAL = "SN0123"


@pytest.fixture(scope="module")
def sim() -> Iterator[SimStation]:
    bench = SimBench.create(Amplifier.from_serial(SERIAL), seed=3, time_scale=0.0)
    with SimStation.start(bench, latency_s=0.0) as running:
        yield running


def test_repeated_runs_spread_by_analyzer_noise_only(sim: SimStation, spec: Spec) -> None:
    with Station.open(
        sim.generator_server.resource_name, sim.analyzer_server.resource_name, timeout_s=0.5
    ) as station:
        station.prepare()
        with pytest.raises(ValueError, match="at least 2"):
            repeat_dut(station, spec, SERIAL, 1)
        runs = repeat_dut(station, spec, SERIAL, 5)
    assert len(runs) == 5
    assert all(r.status is Status.PASS for run in runs for r in run)
    rows = {row.key.label: row for row in repeatability(runs)}
    gain = rows["gain_center"]
    assert gain.n == 5
    assert gain.n_error == 0
    assert gain.std is not None
    assert 0 < gain.std < 0.1
    assert gain.pt_ratio is not None
    assert gain.pt_ratio < 0.3


def test_cli_repeat_prints_the_table(sim: SimStation, capsys: pytest.CaptureFixture[str]) -> None:
    args = ["repeat", "--dut", SERIAL, "--repeats", "3", "--poll"]
    args += ["--generator", sim.generator_server.resource_name]
    args += ["--analyzer", sim.analyzer_server.resource_name]
    assert main(args) == 0
    out = capsys.readouterr().out
    assert "3 repetitions" in out
    assert "P/T" in out
    assert "gain_center" in out
    assert "op1db" in out
