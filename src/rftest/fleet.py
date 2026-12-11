"""Run the test plan on a simulated production lot.

A fleet is N amplifiers with serials ``SN0001`` ... built from one lot seed.
A seeded fraction of them gets an injected fault, chosen at random. The fault
plan is stored in the run's notes (as JSON) so the report can check that every
injected fault was caught. Everything here is simulation: there is no real lot.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from rftest.datalog import DataLog, RunInfo
from rftest.measurements import Station, StationConfig
from rftest.results import TestResult
from rftest.sim.dut import Amplifier, DutFault
from rftest.sim.instruments import SimBench
from rftest.sim.server import SimStation
from rftest.spec import Spec
from rftest.suite import run_dut

log = logging.getLogger(__name__)

FAULTS = (DutFault.LOW_GAIN, DutFault.EXCESS_HARMONICS, DutFault.EARLY_COMPRESSION, DutFault.DEAD)


@dataclass(frozen=True)
class FleetConfig:
    units: int = 200
    lot_seed: int = 1
    fault_rate: float = 0.05
    serial_prefix: str = "SN"
    time_scale: float = 0.0  # simulated instrument delays; 0 runs as fast as the I/O allows
    analyzer_seed: int = 0

    def __post_init__(self) -> None:
        if self.units < 1:
            raise ValueError("units must be at least 1")
        if not 0.0 <= self.fault_rate <= 1.0:
            raise ValueError("fault_rate must be between 0 and 1")


@dataclass(frozen=True)
class FleetPlan:
    serials: tuple[str, ...]
    faults: dict[str, frozenset[DutFault]] = field(default_factory=dict)

    def to_json(self) -> str:
        return json.dumps(
            {"injected_faults": {s: sorted(f.value for f in fs) for s, fs in self.faults.items()}}
        )

    @staticmethod
    def injected_from_notes(notes: str) -> dict[str, list[str]]:
        try:
            data = json.loads(notes)
        except (json.JSONDecodeError, TypeError):
            return {}
        faults = data.get("injected_faults", {}) if isinstance(data, dict) else {}
        return {str(k): list(v) for k, v in faults.items()}


def plan_fleet(config: FleetConfig) -> FleetPlan:
    """Serial numbers and the faults to inject. Deterministic for a given config."""
    width = max(4, len(str(config.units)))
    serials = tuple(f"{config.serial_prefix}{i:0{width}d}" for i in range(1, config.units + 1))
    rng = np.random.default_rng(config.lot_seed)
    faults = {}
    for serial in serials:
        if rng.random() < config.fault_rate:
            faults[serial] = frozenset({FAULTS[int(rng.integers(len(FAULTS)))]})
    return FleetPlan(serials, faults)


@dataclass(frozen=True)
class FleetResult:
    run_id: str
    plan: FleetPlan
    results: list[TestResult]


Progress = Callable[[int, int, str], None]


def run_fleet(
    config: FleetConfig,
    spec: Spec,
    db_path: str | Path,
    station_config: StationConfig | None = None,
    progress: Progress | None = None,
) -> FleetResult:
    """Test every unit of the lot on one simulated station, logging each DUT atomically."""
    plan = plan_fleet(config)
    bench = SimBench.create(seed=config.analyzer_seed, time_scale=config.time_scale)
    all_results: list[TestResult] = []
    with (
        SimStation.start(bench, latency_s=0.0) as sim,
        Station.open(
            sim.generator_server.resource_name,
            sim.analyzer_server.resource_name,
            station_config,
        ) as station,
        DataLog(db_path) as datalog,
    ):
        station.prepare()
        run_id = datalog.start_run(
            RunInfo(
                spec_path=spec.source,
                spec_sha256=spec.sha256,
                part_number=spec.part_number,
                generator_idn=str(station.generator.identity),
                analyzer_idn=str(station.analyzer.identity),
                lot_seed=config.lot_seed,
                notes=plan.to_json(),
                cal_path=station.config.calibration.source,
                cal_sha256=station.config.calibration.sha256,
            )
        )
        for index, serial in enumerate(plan.serials, start=1):
            unit = Amplifier.from_serial(
                serial, config.lot_seed, plan.faults.get(serial, frozenset())
            )
            sim.bench.insert_dut(unit)
            results = run_dut(station, spec, serial)
            datalog.log_results(run_id, results)
            all_results.extend(results)
            if progress:
                progress(index, len(plan.serials), serial)
        datalog.finish_run(run_id)
    return FleetResult(run_id, plan, all_results)
