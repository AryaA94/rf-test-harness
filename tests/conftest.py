from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from rftest.drivers import SignalGenerator, SpectrumAnalyzer
from rftest.measurements import Station
from rftest.sim.instruments import SimBench
from rftest.sim.server import SimStation
from rftest.spec import Spec, load_spec

SPEC_PATH = Path(__file__).resolve().parents[1] / "specs" / "amplifier.yaml"

# Simulated delays are scaled down so the suite runs quickly; the code paths
# (overlapped operations, *OPC? waits) are the same as at full scale.
TEST_TIME_SCALE = 0.1


@pytest.fixture
def station() -> Iterator[SimStation]:
    bench = SimBench.create(seed=1234, time_scale=TEST_TIME_SCALE)
    with SimStation.start(bench, latency_s=0.0) as running:
        yield running


@pytest.fixture
def generator(station: SimStation) -> Iterator[SignalGenerator]:
    with SignalGenerator.open(station.generator_server.resource_name, timeout_s=0.5) as sg:
        yield sg


@pytest.fixture
def analyzer(station: SimStation) -> Iterator[SpectrumAnalyzer]:
    with SpectrumAnalyzer.open(station.analyzer_server.resource_name, timeout_s=0.5) as sa:
        yield sa


@pytest.fixture
def rf_station(station: SimStation) -> Iterator[Station]:
    with Station.open(
        station.generator_server.resource_name,
        station.analyzer_server.resource_name,
        timeout_s=0.5,
    ) as opened:
        opened.prepare()
        yield opened


@pytest.fixture(scope="session")
def spec() -> Spec:
    return load_spec(SPEC_PATH)


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("rftest", "RF production suite (tests/rf)")
    group.addoption(
        "--serials",
        default="SN0001,SN0002,SN0003,SN0004,SN0005",
        help="comma-separated DUT serial numbers to test",
    )
    group.addoption("--lot-seed", type=int, default=0, help="seed for simulated unit variation")
    group.addoption(
        "--fault",
        action="append",
        default=[],
        metavar="SERIAL=FAULT",
        help="inject a fault into one simulated unit, e.g. SN0003=early_compression",
    )
    group.addoption("--db", default=None, help="log RF suite results to this SQLite file")
