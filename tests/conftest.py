from __future__ import annotations

from collections.abc import Iterator

import pytest

from rftest.drivers import SignalGenerator, SpectrumAnalyzer
from rftest.sim.instruments import SimBench
from rftest.sim.server import SimStation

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
