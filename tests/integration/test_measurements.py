"""Flatness, P1dB and harmonic measurements, validated against the model's true values."""

from __future__ import annotations

import numpy as np
import pytest

from rftest.measurements import (
    MeasurementError,
    Station,
    flatness_db,
    gain_sweep,
    measure_harmonics,
    measure_p1db,
)
from rftest.sim.dut import Amplifier, AmplifierParams
from rftest.sim.server import SimStation
from rftest.spec import Spec

SERIALS = ["SN0101", "SN0102", "SN0103", "SN0104", "SN0105"]


@pytest.mark.parametrize("serial", SERIALS)
def test_flatness_matches_model(
    station: SimStation, rf_station: Station, spec: Spec, serial: str
) -> None:
    amp = Amplifier.from_serial(serial)
    station.bench.insert_dut(amp)
    freqs = spec.flatness_frequencies()
    points = gain_sweep(rf_station, freqs, -30.0)
    truth = np.ptp([amp.small_signal_gain_db(f) for f in freqs])
    # Each point carries ~0.02 dB rms jitter; the p-p of 21 points can be pushed by a few of those.
    assert flatness_db(points) == pytest.approx(truth, abs=0.1)


@pytest.mark.parametrize("serial", SERIALS)
def test_p1db_matches_closed_form(
    station: SimStation, rf_station: Station, spec: Spec, serial: str
) -> None:
    amp = Amplifier.from_serial(serial)
    station.bench.insert_dut(amp)
    sweep = spec.conditions.p1db
    result = measure_p1db(rf_station, 2e9, sweep.start_pin_dbm, sweep.stop_pin_dbm)
    assert result.op1db_dbm == pytest.approx(amp.output_p1db_dbm(), abs=0.15)
    assert result.small_signal_gain_db == pytest.approx(amp.small_signal_gain_db(2e9), abs=0.1)
    # Coarse sweep from -30 dBm plus about log2(1 / 0.05) bisection steps.
    assert len(result.points) < 45


def test_p1db_not_reached_is_an_error_not_a_value(station: SimStation, rf_station: Station) -> None:
    station.bench.insert_dut(Amplifier.from_serial("SN0106"))
    with pytest.raises(MeasurementError, match="not reached"):
        measure_p1db(rf_station, 2e9, -30.0, -10.0)


def test_p1db_never_drives_above_stop_level(station: SimStation, rf_station: Station) -> None:
    station.bench.insert_dut(Amplifier.from_serial("SN0107"))
    with pytest.raises(MeasurementError):
        measure_p1db(rf_station, 2e9, -30.0, -12.5, coarse_step_db=1.0)
    assert rf_station.generator.power_dbm() == -12.5


@pytest.mark.parametrize("serial", SERIALS)
def test_harmonics_match_model(station: SimStation, rf_station: Station, serial: str) -> None:
    amp = Amplifier.from_serial(serial)
    station.bench.insert_dut(amp)
    fundamental, harmonics = measure_harmonics(rf_station, 2e9, -15.0)
    assert fundamental == pytest.approx(amp.output_power_dbm(2e9, -15.0), abs=0.1)
    for h in harmonics:
        assert not h.below_floor
        assert h.level_dbc == pytest.approx(amp.harmonic_dbc(2e9, -15.0, h.order), abs=0.15)


def test_harmonic_below_noise_floor_is_flagged(station: SimStation, rf_station: Station) -> None:
    # Absurdly high intercept points: the harmonics are far under the noise floor.
    clean = Amplifier("CLEAN", AmplifierParams(oip2_dbm=200.0, oip3_dbm=200.0))
    station.bench.insert_dut(clean)
    fundamental, harmonics = measure_harmonics(rf_station, 2e9, -15.0)
    for h in harmonics:
        assert h.below_floor
        # The reported upper bound is the floor (about -100 dBm), relative to the carrier.
        assert -120 < h.level_dbc + fundamental < -90
