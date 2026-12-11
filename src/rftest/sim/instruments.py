"""Simulated signal generator and spectrum analyzer.

The two instruments are wired together through a :class:`SimBench`: the
analyzer's RF input sees whatever the DUT produces from the generator's output.
The vendor name "SimRF" is fictional so that nothing here poses as a real
product.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from rftest.sim.rf import (
    NO_CABLE,
    Cable,
    Dut,
    Spectrum,
    Stimulus,
    ThroughDut,
    Tone,
    dbm_to_mw,
    mw_to_dbm,
)
from rftest.sim.scpi import (
    DATA_STALE,
    ScpiCommandError,
    ScpiInstrument,
    check_range,
    format_number,
    parse_bool,
    parse_frequency,
    parse_power,
)

SG_FREQ_RANGE = (9e3, 6e9)
SG_POWER_RANGE = (-130.0, 20.0)
SA_FREQ_RANGE = (9e3, 7.5e9)
SA_SPAN_RANGE = (100.0, 7.5e9)
SA_RBW_RANGE = (10.0, 10e6)
SA_TRACE_POINTS = 1001


class SimSignalGenerator(ScpiInstrument):
    """CW signal generator: frequency, power level and RF output on/off."""

    FREQ_SETTLE_S = 0.002
    POWER_SETTLE_S = 0.001

    def __init__(self, serial: str = "SG000001", time_scale: float = 1.0) -> None:
        super().__init__(f"SimRF,SG-6000,{serial},1.2.0", time_scale)
        self.freq_hz = 1e9
        self.power_dbm = -20.0
        self.output = False
        self.register("[SOURce:]FREQuency[:CW]", self._set_freq, self._get_freq)
        self.register(
            "[SOURce:]POWer[:LEVel][:IMMediate][:AMPLitude]", self._set_power, self._get_power
        )
        self.register("OUTPut[:STATe]", self._set_output, self._get_output)

    def reset(self) -> None:
        self.freq_hz = 1e9
        self.power_dbm = -20.0
        self.output = False

    def stimulus(self) -> Stimulus:
        return Stimulus(self.freq_hz, self.power_dbm, self.output)

    def _set_freq(self, args: str) -> None:
        self.freq_hz = check_range(parse_frequency(args), *SG_FREQ_RANGE)
        self.start_operation(self.FREQ_SETTLE_S)

    def _get_freq(self) -> str:
        return format_number(self.freq_hz)

    def _set_power(self, args: str) -> None:
        self.power_dbm = check_range(parse_power(args), *SG_POWER_RANGE)
        self.start_operation(self.POWER_SETTLE_S)

    def _get_power(self) -> str:
        return format_number(self.power_dbm)

    def _set_output(self, args: str) -> None:
        self.output = parse_bool(args)
        self.start_operation(self.POWER_SETTLE_S)

    def _get_output(self) -> str:
        return "1" if self.output else "0"


@dataclass(frozen=True)
class _Sweep:
    """Result of one completed sweep: the peak in the span and the total power."""

    peak_freq_hz: float
    peak_dbm: float
    channel_power_dbm: float


class SimSpectrumAnalyzer(ScpiInstrument):
    """Swept spectrum analyzer with a single peak marker.

    A sweep is started with ``INIT`` and runs for the auto-coupled sweep time;
    ``*OPC?`` blocks until it is done. Marker queries read the last completed
    sweep. Reading a marker before any sweep, or while a sweep is still
    running, puts -230 "Data corrupt or stale" in the error queue.

    Measurement imperfections modelled: displayed average noise level (DANL),
    noise adding to the tone power in each resolution bandwidth, trace-point
    frequency quantisation, and a small random amplitude jitter.
    """

    DANL_DBM_PER_HZ = -150.0
    AMPLITUDE_JITTER_DB = 0.02
    MIN_SWEEP_S = 0.002

    def __init__(
        self,
        source: SimSignalGenerator,
        dut: Dut | None = None,
        serial: str = "SA000001",
        seed: int = 0,
        time_scale: float = 1.0,
        input_cable: Cable = NO_CABLE,
        output_cable: Cable = NO_CABLE,
    ) -> None:
        super().__init__(f"SimRF,SA-7000,{serial},2.4.1", time_scale)
        self.source = source
        self.dut: Dut = dut if dut is not None else ThroughDut()
        self.input_cable = input_cable
        self.output_cable = output_cable
        self.rng = np.random.default_rng(seed)
        self.center_hz = 1e9
        self.span_hz = 10e6
        self.rbw_hz = 100e3
        self._last: _Sweep | None = None
        self._marker: tuple[float, float] | None = None
        self.register("[SENSe:]FREQuency:CENTer", self._set_center, self._get_center)
        self.register("[SENSe:]FREQuency:SPAN", self._set_span, self._get_span)
        self.register("[SENSe:]BANDwidth[:RESolution]", self._set_rbw, self._get_rbw)
        self.register("[SENSe:]SWEep:TIME", getter=lambda: format_number(self.sweep_time_s))
        self.register("INITiate[:IMMediate]", self._no_args(self._initiate))
        self.register("CALCulate:MARKer:MAXimum", self._no_args(self._marker_max))
        self.register("CALCulate:MARKer:X", getter=self._marker_x)
        self.register("CALCulate:MARKer:Y", getter=self._marker_y)
        self.register("MEASure:POWer", getter=self._measure_power)

    def reset(self) -> None:
        self.center_hz = 1e9
        self.span_hz = 10e6
        self.rbw_hz = 100e3
        self._last = None
        self._marker = None

    def invalidate(self) -> None:
        """Forget the last sweep, e.g. after the DUT in the fixture changes."""
        self._last = None
        self._marker = None

    # -- settings -------------------------------------------------------------------

    def _set_center(self, args: str) -> None:
        self.center_hz = check_range(parse_frequency(args), *SA_FREQ_RANGE)
        self._last = None

    def _get_center(self) -> str:
        return format_number(self.center_hz)

    def _set_span(self, args: str) -> None:
        self.span_hz = check_range(parse_frequency(args), *SA_SPAN_RANGE)
        self._last = None

    def _get_span(self) -> str:
        return format_number(self.span_hz)

    def _set_rbw(self, args: str) -> None:
        self.rbw_hz = check_range(parse_frequency(args), *SA_RBW_RANGE)
        self._last = None

    def _get_rbw(self) -> str:
        return format_number(self.rbw_hz)

    @property
    def sweep_time_s(self) -> float:
        """Auto-coupled sweep time, the usual k * span / RBW^2 rule with k = 2.5."""
        return max(self.MIN_SWEEP_S, 2.5 * self.span_hz / self.rbw_hz**2)

    # -- measurement ----------------------------------------------------------------

    def _input_spectrum(self) -> Spectrum:
        """What reaches the analyzer input: generator -> input cable -> DUT -> output cable.

        Cable loss is applied to the tones only. The noise density is left as
        the DUT produced it: a passive cable at room temperature cannot pull
        noise below thermal, and the analyzer's own DANL dominates anyway.
        """
        stimulus = self.source.stimulus()
        at_dut = Stimulus(
            stimulus.freq_hz,
            stimulus.power_dbm - self.input_cable.loss_db(stimulus.freq_hz),
            stimulus.enabled,
        )
        out = self.dut.respond(at_dut)
        tones = tuple(
            Tone(t.freq_hz, t.power_dbm - self.output_cable.loss_db(t.freq_hz)) for t in out.tones
        )
        return Spectrum(tones, out.noise_dbm_per_hz)

    def _sweep(self) -> _Sweep:
        spectrum = self._input_spectrum()
        if not self.source.operation_complete():
            # The generator is still settling: its level is not where it was set yet.
            # A driver that skips *OPC? after changing the source sees this error.
            drop_db = float(self.rng.uniform(1.0, 6.0))
            spectrum = Spectrum(
                tones=tuple(Tone(t.freq_hz, t.power_dbm - drop_db) for t in spectrum.tones),
                noise_dbm_per_hz=spectrum.noise_dbm_per_hz,
            )
        low = self.center_hz - self.span_hz / 2
        high = self.center_hz + self.span_hz / 2
        bin_hz = self.span_hz / (SA_TRACE_POINTS - 1)
        # Noise in one RBW: the analyzer's own DANL plus whatever arrives at its input.
        noise_mw = dbm_to_mw(self.DANL_DBM_PER_HZ + 10 * math.log10(self.rbw_hz)) + dbm_to_mw(
            spectrum.noise_dbm_per_hz + 10 * math.log10(self.rbw_hz)
        )
        # Noise power in a bin is exponentially distributed; the trace peak of a
        # noise-only span is the largest of the trace points.
        noise_trace = self.rng.exponential(size=SA_TRACE_POINTS)
        noise_peak_mw = noise_mw * float(noise_trace.max())
        noise_peak_freq = low + int(noise_trace.argmax()) * bin_hz
        tones = spectrum.tones_in(low, high)
        total_mw = noise_mw * (self.span_hz / self.rbw_hz) + sum(
            dbm_to_mw(t.power_dbm) for t in tones
        )
        peak_freq, peak_mw = noise_peak_freq, noise_peak_mw
        for tone in tones:
            measured_mw = dbm_to_mw(tone.power_dbm) + noise_mw * float(self.rng.exponential())
            if measured_mw > peak_mw:
                index = round((tone.freq_hz - low) / bin_hz)
                peak_freq, peak_mw = low + index * bin_hz, measured_mw
        jitter = float(self.rng.normal(0.0, self.AMPLITUDE_JITTER_DB))
        return _Sweep(peak_freq, mw_to_dbm(peak_mw) + jitter, mw_to_dbm(total_mw) + jitter)

    def _initiate(self) -> None:
        self._last = self._sweep()
        self._marker = None
        self.start_operation(self.sweep_time_s)

    def _completed_sweep(self) -> _Sweep:
        if self._last is None or not self.operation_complete():
            raise ScpiCommandError(DATA_STALE, "no completed sweep")
        return self._last

    def _marker_max(self) -> None:
        sweep = self._completed_sweep()
        self._marker = (sweep.peak_freq_hz, sweep.peak_dbm)

    def _marker_value(self, index: int) -> str:
        if self._marker is None:
            raise ScpiCommandError(DATA_STALE, "marker not placed")
        return format_number(self._marker[index])

    def _marker_x(self) -> str:
        return self._marker_value(0)

    def _marker_y(self) -> str:
        return self._marker_value(1)

    def _measure_power(self) -> str:
        """Channel power over the span. MEASure runs its own sweep and blocks."""
        sweep = self._sweep()
        self.sleep(self.sweep_time_s)
        return format_number(sweep.channel_power_dbm)


@dataclass
class SimBench:
    """A generator wired through a DUT into an analyzer, sharing one clock scale."""

    generator: SimSignalGenerator
    analyzer: SimSpectrumAnalyzer

    @classmethod
    def create(
        cls,
        dut: Dut | None = None,
        seed: int = 0,
        time_scale: float = 1.0,
        input_cable: Cable = NO_CABLE,
        output_cable: Cable = NO_CABLE,
    ) -> SimBench:
        generator = SimSignalGenerator(time_scale=time_scale)
        analyzer = SimSpectrumAnalyzer(
            generator,
            dut,
            seed=seed,
            time_scale=time_scale,
            input_cable=input_cable,
            output_cable=output_cable,
        )
        return cls(generator, analyzer)

    def insert_dut(self, dut: Dut) -> None:
        """Swap the unit in the fixture, as an operator would between tests."""
        with self.analyzer.lock:
            self.analyzer.dut = dut
            self.analyzer.invalidate()


# Example cables for a simulated station with real-looking path loss
# (``rftest-sim --cables``). About 1.7 dB in and 2.3 dB out at 2 GHz.
SIM_INPUT_CABLE = Cable(connector_db=0.3, db_at_1ghz=0.9, db_per_ghz=0.05)
SIM_OUTPUT_CABLE = Cable(connector_db=0.4, db_at_1ghz=1.2, db_per_ghz=0.08)
SIM_CAL_FREQS_HZ = tuple(50e6 * k for k in range(1, 151))  # 50 MHz to 7.5 GHz


def sim_calibration_points() -> dict[str, list[tuple[float, float]]]:
    """Loss points a calibration of the simulated cables would produce.

    In a real lab these come from measuring each path with a power sensor at
    the DUT reference plane. Here they are sampled from the cable model, so
    they are exact at the points and the only error left is interpolation.
    """
    return {
        "input": [(f, SIM_INPUT_CABLE.loss_db(f)) for f in SIM_CAL_FREQS_HZ],
        "output": [(f, SIM_OUTPUT_CABLE.loss_db(f)) for f in SIM_CAL_FREQS_HZ],
    }
