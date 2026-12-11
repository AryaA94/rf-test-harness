"""How the station applies path loss, using recording fakes instead of instruments."""

from __future__ import annotations

from typing import Any, cast

import pytest

from rftest.calibration import LossTable, PathCalibration
from rftest.drivers import SignalGenerator, SpectrumAnalyzer
from rftest.drivers.instrument import Marker
from rftest.measurements import MeasurementError, Station, StationConfig, measure_harmonics


class RecordingGenerator:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.power_limit_dbm: float | None = None

    def set_frequency(self, freq_hz: float) -> None:
        self.calls.append(("freq", freq_hz))

    def set_power(self, power_dbm: float) -> None:
        assert self.power_limit_dbm is None or power_dbm <= self.power_limit_dbm
        self.calls.append(("power", round(power_dbm, 6)))

    def set_output(self, enabled: bool) -> None:
        self.calls.append(("output", enabled))


class ToneAnalyzer:
    """Returns a peak exactly where asked, at a level set per frequency."""

    poll_sweeps = False

    def __init__(self, levels: dict[float, float]) -> None:
        self.levels = levels
        self.asked: list[float] = []

    def measure_peak(self, center_hz: float, span_hz: float, rbw_hz: float | None = None) -> Marker:
        self.asked.append(center_hz)
        return Marker(center_hz, self.levels.get(center_hz, -120.0))


# Input loss 3 dB at 1 GHz, 1 dB at 2 GHz; output loss 1 dB up to 2 GHz, 3 dB at 4 GHz.
CAL = PathCalibration(
    input=LossTable((1e9, 2e9), (3.0, 1.0)),
    output=LossTable((1e9, 2e9, 4e9, 4.1e9), (1.0, 1.0, 3.0, 3.0)),
)


def make_station(levels: dict[float, float] | None = None) -> tuple[Station, RecordingGenerator]:
    gen = RecordingGenerator()
    analyzer = ToneAnalyzer(levels or {})
    station = Station(
        cast(SignalGenerator, gen),
        cast(SpectrumAnalyzer, analyzer),
        StationConfig(calibration=CAL, max_input_dbm=0.0),
    )
    return station, gen


def test_input_loss_is_added_to_the_generator_setting() -> None:
    station, gen = make_station()
    station.source(1e9, -10.0)
    assert gen.calls == [("freq", 1e9), ("power", -7.0), ("output", True)]
    assert gen.power_limit_dbm == 3.0  # max input 0 dBm at the DUT + 3 dB loss


def test_power_is_lowered_before_moving_to_a_lower_loss_frequency() -> None:
    station, gen = make_station()
    station.source(1e9, -10.0)  # generator at -7 dBm
    gen.calls.clear()
    station.source(2e9, -10.0)  # loss drops 3 -> 1 dB: generator must go to -9 dBm
    assert gen.calls == [("power", -9.0), ("freq", 2e9)]


def test_power_is_raised_after_moving_to_a_higher_loss_frequency() -> None:
    station, gen = make_station()
    station.source(2e9, -10.0)
    gen.calls.clear()
    station.source(1e9, -10.0)
    assert gen.calls == [("freq", 1e9), ("power", -7.0)]


def test_uncalibrated_frequency_changes_nothing() -> None:
    station, gen = make_station()
    with pytest.raises(MeasurementError, match=r"input path: .*outside the calibrated range"):
        station.source(3e9, -10.0)
    assert gen.calls == []


def test_reading_adds_output_loss() -> None:
    station, _ = make_station({2e9: 5.0})
    assert station.read_tone(2e9) == 6.0


def test_harmonics_are_corrected_at_their_own_frequency() -> None:
    # Fundamental reads 5 dBm (6 dBm at the DUT); 2nd harmonic reads -40 dBm at
    # 4 GHz where the loss is 3 dB, so -37 dBm at the DUT: -43 dBc, not -45 dBc.
    station, _ = make_station({2e9: 5.0, 4e9: -40.0})
    fundamental, harmonics = measure_harmonics(station, 2e9, -10.0, orders=(2,))
    assert fundamental == 6.0
    assert harmonics[0].level_dbc == pytest.approx(-43.0)
    assert not harmonics[0].below_floor


def test_harmonic_outside_calibration_is_an_error_not_a_number() -> None:
    station, _ = make_station({2e9: 5.0})
    with pytest.raises(MeasurementError, match="output path"):
        measure_harmonics(station, 2e9, -10.0, orders=(3,))  # 6 GHz: not calibrated
