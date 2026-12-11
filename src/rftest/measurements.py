"""RF measurements built on the instrument drivers.

The functions here only know about the generator and analyzer drivers, never
about the simulator, so they would run unchanged against real instruments
that speak the same commands.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

from rftest.calibration import CalibrationError, PathCalibration
from rftest.drivers import SignalGenerator, SpectrumAnalyzer


class MeasurementError(Exception):
    """The instruments responded, but the result cannot be trusted (e.g. no signal found)."""


@dataclass(frozen=True)
class StationConfig:
    """Fixed settings of the test station.

    ``calibration`` holds the cable losses between the generator and the DUT,
    and between the DUT and the analyzer, versus frequency. The default is no
    correction (0 dB), which matches a simulator run without ``--cables``.
    """

    span_hz: float = 1e6
    rbw_hz: float = 10e3
    calibration: PathCalibration = field(default_factory=PathCalibration.none)
    # The tone peak must lie within this distance of the expected frequency.
    freq_tolerance_hz: float = 5e3
    # Below this level a peak is treated as "no signal" rather than a measurement.
    min_signal_dbm: float = -90.0
    # Safety limit on the power reaching the DUT input.
    max_input_dbm: float = 10.0
    # Wait for sweeps by polling the event status register instead of blocking on *OPC?.
    poll_sweeps: bool = False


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
        # Tightened per frequency in source(); without a loss figure yet, assume none.
        generator.power_limit_dbm = self.config.max_input_dbm
        analyzer.poll_sweeps = self.config.poll_sweeps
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
        self.forget_settings()

    def forget_settings(self) -> None:
        """Drop cached source settings, so the next ``source()`` sends everything.

        Called after an error, when the instrument state is no longer known.
        """
        self._rf_on = False
        self._freq_hz = self._power_dbm = None

    def input_loss_db(self, freq_hz: float) -> float:
        """Calibrated loss from the generator to the DUT input."""
        try:
            return self.config.calibration.input.loss_db(freq_hz)
        except CalibrationError as exc:
            raise MeasurementError(f"input path: {exc}") from exc

    def output_loss_db(self, freq_hz: float) -> float:
        """Calibrated loss from the DUT output to the analyzer."""
        try:
            return self.config.calibration.output.loss_db(freq_hz)
        except CalibrationError as exc:
            raise MeasurementError(f"output path: {exc}") from exc

    def source(self, freq_hz: float, pin_dbm: float) -> None:
        """Drive the DUT input at ``pin_dbm`` (cable loss compensated). Skips unchanged settings.

        Cable loss depends on frequency, so changing frequency changes the power
        that reaches the DUT. When the new generator setting is lower, power is
        lowered before the frequency changes, so the DUT never sees more than
        either the old or the new level.
        """
        loss = self.input_loss_db(freq_hz)  # may raise: then nothing is changed
        setting = pin_dbm + loss
        self.generator.power_limit_dbm = self.config.max_input_dbm + loss
        if self._power_dbm is not None and setting < self._power_dbm:
            self.generator.set_power(setting)
            self._power_dbm = setting
        if freq_hz != self._freq_hz:
            self.generator.set_frequency(freq_hz)
            self._freq_hz = freq_hz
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
        return marker.level_dbm + self.output_loss_db(freq_hz)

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


def gain_sweep(station: Station, freqs_hz: list[float], pin_dbm: float) -> list[GainPoint]:
    """Gain at each frequency, at a fixed small-signal input level."""
    return [measure_gain(station, f, pin_dbm) for f in freqs_hz]


def flatness_db(points: list[GainPoint]) -> float:
    """Peak-to-peak gain variation across the swept points."""
    gains = [p.gain_db for p in points]
    return max(gains) - min(gains)


@dataclass(frozen=True)
class P1dbResult:
    op1db_dbm: float  # output power at 1 dB compression
    ip1db_dbm: float  # input power at 1 dB compression
    small_signal_gain_db: float
    points: tuple[GainPoint, ...]  # every point measured, in measurement order


def measure_p1db(
    station: Station,
    freq_hz: float,
    start_pin_dbm: float,
    stop_pin_dbm: float,
    coarse_step_db: float = 1.0,
    resolution_db: float = 0.05,
) -> P1dbResult:
    """Find the 1 dB compression point with a coarse power sweep, then bisection.

    1. Small-signal gain is the gain at ``start_pin_dbm``.
    2. Step the input up by ``coarse_step_db`` until compression reaches 1 dB.
       Stopping at ``stop_pin_dbm`` without reaching it raises: the DUT is never
       driven harder than the spec allows, and "not found" is not a pass.
    3. Bisect the last bracket until it is narrower than ``resolution_db``,
       then interpolate linearly to exactly 1 dB of compression.

    Assumes compression grows monotonically with drive, which holds for a
    saturating amplifier but not for every device.
    """
    first = measure_gain(station, freq_hz, start_pin_dbm)
    reference = first.gain_db
    measured: list[GainPoint] = [first]

    def compression_at(pin: float) -> float:
        point = measure_gain(station, freq_hz, pin)
        measured.append(point)
        return reference - point.gain_db

    low_pin, low_c = start_pin_dbm, 0.0
    high: tuple[float, float] | None = None
    pin = start_pin_dbm
    while pin < stop_pin_dbm:
        pin = min(pin + coarse_step_db, stop_pin_dbm)
        c = compression_at(pin)
        if c >= 1.0:
            high = (pin, c)
            break
        low_pin, low_c = pin, c
    if high is None:
        raise MeasurementError(
            f"1 dB compression not reached by {stop_pin_dbm} dBm input "
            f"(compression there: {low_c:.2f} dB)"
        )

    high_pin, high_c = high
    while high_pin - low_pin > resolution_db:
        mid = (low_pin + high_pin) / 2
        c = compression_at(mid)
        if c >= 1.0:
            high_pin, high_c = mid, c
        else:
            low_pin, low_c = mid, c

    # Linear interpolation of compression versus input inside the final bracket.
    fraction = (1.0 - low_c) / (high_c - low_c) if high_c != low_c else 0.0
    ip1db = low_pin + fraction * (high_pin - low_pin)
    op1db = ip1db + reference - 1.0
    return P1dbResult(op1db, ip1db, reference, tuple(measured))


@dataclass(frozen=True)
class HarmonicResult:
    order: int
    level_dbc: float  # relative to the fundamental output
    below_floor: bool  # True: no harmonic seen; level_dbc is an upper bound (the floor)


def measure_harmonics(
    station: Station, freq_hz: float, pin_dbm: float, orders: tuple[int, ...] = (2, 3)
) -> tuple[float, list[HarmonicResult]]:
    """Fundamental output level and harmonic levels in dBc.

    For each harmonic the noise floor next to it is also measured. A harmonic
    that does not stand at least 6 dB above that floor is reported as
    "below floor" with the floor as an upper bound, instead of as a noise
    reading that looks like a precise number.
    """
    station.source(freq_hz, pin_dbm)
    fundamental = station.read_tone(freq_hz)
    cfg = station.config
    results = []
    for order in orders:
        target = order * freq_hz
        floor_freq = target + 10 * cfg.span_hz
        # Look up the losses first, so a frequency outside the calibration fails early.
        loss, floor_loss = station.output_loss_db(target), station.output_loss_db(floor_freq)
        floor = station.analyzer.measure_peak(floor_freq, cfg.span_hz, cfg.rbw_hz)
        peak = station.analyzer.measure_peak(target, cfg.span_hz, cfg.rbw_hz)
        visible = (
            abs(peak.freq_hz - target) <= cfg.freq_tolerance_hz
            and peak.level_dbm >= floor.level_dbm + 6.0
        )
        # Cable loss is higher at the harmonic than at the fundamental, so the
        # correction matters for dBc too, not only for absolute levels.
        level = peak.level_dbm + loss if visible else floor.level_dbm + floor_loss
        results.append(HarmonicResult(order, level - fundamental, not visible))
    return fundamental, results
