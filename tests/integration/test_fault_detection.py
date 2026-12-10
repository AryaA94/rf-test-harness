"""Definition of done: every injected fault is caught, and good units pass."""

from __future__ import annotations

import pytest

from rftest.measurements import Station
from rftest.results import Status
from rftest.sim.dut import Amplifier, DutFault
from rftest.sim.server import SimStation
from rftest.spec import Spec
from rftest.suite import dut_passed, run_dut


@pytest.mark.parametrize("serial", ["SN0201", "SN0202", "SN0203", "SN0204", "SN0205"])
def test_good_units_pass_everything(
    station: SimStation, rf_station: Station, spec: Spec, serial: str
) -> None:
    station.bench.insert_dut(Amplifier.from_serial(serial))
    results = run_dut(rf_station, spec, serial)
    assert dut_passed(results), "\n".join(r.describe() for r in results)
    assert len(results) == 8  # gain_center, 3 x gain_band, flatness, op1db, h2, h3


@pytest.mark.parametrize(
    ("fault", "expected"),
    [
        (DutFault.LOW_GAIN, {"gain_center": Status.FAIL}),
        (DutFault.EARLY_COMPRESSION, {"op1db": Status.FAIL}),
        (DutFault.EXCESS_HARMONICS, {"h2": Status.FAIL, "h3": Status.FAIL}),
        (DutFault.DEAD, {"gain_center": Status.ERROR, "op1db": Status.ERROR}),
    ],
)
def test_injected_fault_is_detected_by_its_test(
    station: SimStation,
    rf_station: Station,
    spec: Spec,
    fault: DutFault,
    expected: dict[str, Status],
) -> None:
    serial = "SN0210"
    station.bench.insert_dut(Amplifier.from_serial(serial, faults=frozenset({fault})))
    results = run_dut(rf_station, spec, serial)
    by_name = {r.test_name: r.status for r in results}
    for name, status in expected.items():
        assert by_name[name] is status, "\n".join(r.describe() for r in results)
    assert not dut_passed(results)
    assert rf_station.generator.output_enabled() is False
