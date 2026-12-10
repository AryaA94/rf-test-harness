"""Fixtures for the production RF suite: one simulated station per module, DUTs swapped in."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from rftest.measurements import Station
from rftest.results import TestResult
from rftest.sim.dut import Amplifier, DutFault
from rftest.sim.instruments import SimBench
from rftest.sim.server import SimStation

TIME_SCALE = 0.1


def _faults(config: pytest.Config) -> dict[str, frozenset[DutFault]]:
    faults: dict[str, set[DutFault]] = {}
    for item in config.getoption("--fault"):
        serial, _, name = item.partition("=")
        try:
            faults.setdefault(serial, set()).add(DutFault(name))
        except ValueError:
            choices = ", ".join(f.value for f in DutFault)
            raise pytest.UsageError(f"--fault {item!r}: unknown fault (use {choices})") from None
    return {k: frozenset(v) for k, v in faults.items()}


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "serial" in metafunc.fixturenames:
        serials = [s.strip() for s in metafunc.config.getoption("--serials").split(",") if s]
        metafunc.parametrize("serial", serials)


@pytest.fixture(scope="module")
def sim() -> Iterator[SimStation]:
    with SimStation.start(SimBench.create(seed=99, time_scale=TIME_SCALE), latency_s=0) as running:
        yield running


@pytest.fixture(scope="module")
def bench(sim: SimStation) -> Iterator[Station]:
    with Station.open(
        sim.generator_server.resource_name, sim.analyzer_server.resource_name
    ) as opened:
        opened.prepare()
        yield opened


@pytest.fixture
def dut(sim: SimStation, bench: Station, request: pytest.FixtureRequest, serial: str) -> str:
    """Put the unit with this serial in the fixture and return its serial."""
    faults = _faults(request.config).get(serial, frozenset())
    unit = Amplifier.from_serial(serial, request.config.getoption("--lot-seed"), faults)
    sim.bench.insert_dut(unit)
    return serial


@pytest.fixture(scope="session")
def rf_results() -> list[TestResult]:
    """Every result produced by the RF suite in this session."""
    return []
