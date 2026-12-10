"""First measurement: gain at band centre, checked against the model's true gain."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from rftest.drivers import OutOfRangeError
from rftest.measurements import MeasurementError, Station, measure_gain
from rftest.sim.dut import Amplifier, DutFault
from rftest.sim.server import SimStation

CENTER_HZ = 2.0e9
PIN_DBM = -30.0


@pytest.fixture
def rf_station(station: SimStation) -> Iterator[Station]:
    with Station.open(
        station.generator_server.resource_name,
        station.analyzer_server.resource_name,
        timeout_s=0.5,
    ) as opened:
        opened.prepare()
        yield opened


@pytest.mark.parametrize("serial", ["SN0001", "SN0002", "SN0003", "SN0004", "SN0005"])
def test_gain_at_centre_matches_model(
    station: SimStation, rf_station: Station, serial: str
) -> None:
    amp = Amplifier.from_serial(serial)
    station.bench.insert_dut(amp)
    with rf_station.rf_safe():
        point = measure_gain(rf_station, CENTER_HZ, PIN_DBM)
    # Tolerance: analyzer jitter is 0.02 dB rms; 0.1 dB is five sigma.
    assert point.gain_db == pytest.approx(amp.small_signal_gain_db(CENTER_HZ), abs=0.1)
    assert rf_station.generator.output_enabled() is False  # left safe


def test_low_gain_unit_measures_about_3db_low(station: SimStation, rf_station: Station) -> None:
    good = Amplifier.from_serial("SN0009")
    bad = Amplifier.from_serial("SN0009", faults=frozenset({DutFault.LOW_GAIN}))
    station.bench.insert_dut(good)
    g_good = measure_gain(rf_station, CENTER_HZ, PIN_DBM).gain_db
    station.bench.insert_dut(bad)
    g_bad = measure_gain(rf_station, CENTER_HZ, PIN_DBM).gain_db
    assert g_good - g_bad == pytest.approx(3.0, abs=0.1)


def test_dead_unit_raises_instead_of_reporting_a_number(
    station: SimStation, rf_station: Station
) -> None:
    station.bench.insert_dut(Amplifier.from_serial("SN0010", faults=frozenset({DutFault.DEAD})))
    with pytest.raises(MeasurementError, match=r"no tone|detection threshold"):
        measure_gain(rf_station, CENTER_HZ, PIN_DBM)


def test_rf_safe_turns_output_off_after_error(station: SimStation, rf_station: Station) -> None:
    station.bench.insert_dut(Amplifier.from_serial("SN0011", faults=frozenset({DutFault.DEAD})))
    with pytest.raises(MeasurementError), rf_station.rf_safe():
        measure_gain(rf_station, CENTER_HZ, PIN_DBM)
    assert rf_station.generator.output_enabled() is False


def test_input_power_safety_limit(rf_station: Station) -> None:
    with pytest.raises(OutOfRangeError):
        rf_station.source(CENTER_HZ, rf_station.config.max_input_dbm + 1)
