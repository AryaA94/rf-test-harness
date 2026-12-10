"""RF measurements built on the instrument drivers.

The functions here only know about the generator and analyzer drivers, never
about the simulator, so they would run unchanged against real instruments
that speak the same commands.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from rftest.drivers import SignalGenerator, SpectrumAnalyzer


class MeasurementError(Exception):
    """The instruments responded, but the result cannot be trusted (e.g. no signal found)."""


@dataclass(frozen=True)
class StationConfig:
    """Fixed settings of the test station.

    ``input_loss_db`` and ``output_loss_db`` are the cable losses between the
    generator and the DUT, and between the DUT and the analyzer. They are 0
    in the simulator; with real cables they would come from a calibration.
    """

    span_hz: float = 1e6
    rbw_hz: float = 10e3
    input_loss_db: float = 0.0
    output_loss_db: float = 0.0
    # The tone peak must lie within this distance of the expected frequency.
    freq_tolerance_hz: float = 5e3
    # Below this level a peak is treated as "no signal" rather than a measurement.
    min_signal_dbm: float = -90.0
    # Safety limit on the generator, protecting the DUT input.
    max_input_dbm: float = 10.0


@dataclass(frozen=True)
class GainPoint:
    freq_hz: float
    pin_dbm: float  # at the DUT input
    pout_dbm: float  # at the DUT output
    gain_db: float


class Station:
    """A generator and an analyzer used together to test one DUT at a time."""

    def __init__(
        self,
        generator: SignalGenerator,
        analyzer: SpectrumAnalyzer,
        config: StationConfig | None = None,
    ) -> None:
        self.generator = generator
        self.analyzer = analyzer
        self.config = config or StationConfig()
        generator.power_limit_dbm = self.config.max_input_dbm + self.config.input_loss_db
        self._rf_on = False
        self._freq_hz: float | None = None
        self._power_dbm: float | None = None

    @classmethod
    def open(
        cls,
        generator_resource: str,
        analyzer_resource: str,
        config: StationConfig | None = None,
        timeout_s: float = 2.0,
    ) -> Station:
        generator = SignalGenerator.open(generator_resource, timeout_s=timeout_s)
        try:
            analyzer = SpectrumAnalyzer.open(analyzer_resource, timeout_s=timeout_s)
        except Exception:
            generator.close()
            raise
        return cls(generator, analyzer, config)

    def prepare(self) -> None:
        """Put both instruments in a known state with the RF output off."""
        self.generator.reset()
        self.analyzer.reset()
        self._rf_on = False
        self._freq_hz = self._power_dbm = None

    def source(self, freq_hz: float, pin_dbm: float) -> None:
        """Drive the DUT input at ``pin_dbm`` (cable loss compensated). Skips unchanged settings."""
        if freq_hz != self._freq_hz:
            self.generator.set_frequency(freq_hz)
            self._freq_hz = freq_hz
        setting = pin_dbm + self.config.input_loss_db
        if setting != self._power_dbm:
            self.generator.set_power(setting)
            self._power_dbm = setting
        if not self._rf_on:
            self.generator.set_output(True)
            self._rf_on = True

    def rf_off(self) -> None:
        self.generator.set_output(False)
        self._rf_on = False

    @contextmanager
    def rf_safe(self) -> Iterator[Station]:
        """Turn the RF output off when the block exits, even on error."""
        try:
            yield self
        finally:
            try:
                self.rf_off()
            except Exception:
                self._rf_on = False  # best effort; the original error matters more

    def read_tone(self, freq_hz: float) -> float:
        """Level of the tone at ``freq_hz`` at the DUT output, in dBm.

        Raises :class:`MeasurementError` if the strongest signal in the span is
        not at the expected frequency or is too weak to be a real tone, so a
        missing signal can never be reported as a (very low) measurement.
        """
        cfg = self.config
        marker = self.analyzer.measure_peak(freq_hz, cfg.span_hz, cfg.rbw_hz)
        if abs(marker.freq_hz - freq_hz) > cfg.freq_tolerance_hz:
            raise MeasurementError(
                f"no tone at {freq_hz / 1e6:.3f} MHz: strongest peak is at "
                f"{marker.freq_hz / 1e6:.3f} MHz ({marker.level_dbm:.1f} dBm)"
            )
        if marker.level_dbm < cfg.min_signal_dbm:
            raise MeasurementError(
                f"tone at {freq_hz / 1e6:.3f} MHz is {marker.level_dbm:.1f} dBm, "
                f"below the {cfg.min_signal_dbm:.0f} dBm detection threshold"
            )
        return marker.level_dbm + cfg.output_loss_db

    def close(self) -> None:
        self.generator.close()
        self.analyzer.close()

    def __enter__(self) -> Station:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def measure_gain(station: Station, freq_hz: float, pin_dbm: float) -> GainPoint:
    """Gain at one frequency and input level: output tone level minus input level."""
    station.source(freq_hz, pin_dbm)
    pout = station.read_tone(freq_hz)
    return GainPoint(freq_hz, pin_dbm, pout, pout - pin_dbm)
