"""Simulated RF amplifier (the device under test).

The model is behavioural, not physical: it produces the effects the test
suite needs to measure, with plausible magnitudes. Equations and parameter
values are documented in ``docs/dut_model.md``.

Per-unit variation comes from a random generator seeded with a hash of the
lot seed and the serial number, so the same serial always gives the same unit,
on every machine and in every process.
"""

from __future__ import annotations

import enum
import hashlib
import math
from dataclasses import dataclass, replace

import numpy as np

from rftest.sim.rf import THERMAL_NOISE_DBM_PER_HZ, Spectrum, Stimulus, Tone

RAPP_SMOOTHNESS = 2.0


class DutFault(enum.Enum):
    """Defects that can be injected into a simulated unit."""

    LOW_GAIN = "low_gain"  # gain 3 dB below nominal
    EXCESS_HARMONICS = "excess_harmonics"  # intercept points 15 dB (2nd) / 10 dB (3rd) lower
    EARLY_COMPRESSION = "early_compression"  # saturation 5 dB lower
    DEAD = "dead"  # no output at all


@dataclass(frozen=True)
class AmplifierParams:
    """Everything that defines one unit. Nominal values are class defaults."""

    gain_db: float = 20.0  # small-signal gain at band centre
    center_hz: float = 2.0e9
    bandwidth_3db_hz: float = 700e6  # -3 dB bandwidth of the roll-off
    rolloff_order: int = 3  # Butterworth-like order of the roll-off
    ripple_db: float = 0.15  # peak ripple amplitude
    ripple_period_hz: float = 150e6
    ripple_phase_rad: float = 0.0
    psat_dbm: float = 18.0  # output saturation power (Rapp model)
    oip2_dbm: float = 45.0  # 2nd-harmonic output intercept point
    oip3_dbm: float = 32.0  # 3rd-harmonic output intercept point
    noise_figure_db: float = 4.0
    faults: frozenset[DutFault] = frozenset()


# Standard deviation of each parameter across units (normal distribution).
VARIATION = {
    "gain_db": 0.25,
    "ripple_db": 0.04,
    "psat_dbm": 0.3,
    "oip2_dbm": 1.0,
    "oip3_dbm": 0.8,
    "noise_figure_db": 0.2,
}


def unit_rng(serial: str, lot_seed: int) -> np.random.Generator:
    """Random generator for one unit. Uses SHA-256, not ``hash()``, which is salted per process."""
    digest = hashlib.sha256(f"{lot_seed}:{serial}".encode()).digest()
    return np.random.default_rng(int.from_bytes(digest[:8], "big"))


def sample_params(
    serial: str, lot_seed: int = 0, faults: frozenset[DutFault] = frozenset()
) -> AmplifierParams:
    rng = unit_rng(serial, lot_seed)
    nominal = AmplifierParams()

    def vary(name: str) -> float:
        return float(getattr(nominal, name) + rng.normal(0.0, VARIATION[name]))

    # Draw order is fixed so a given serial always maps to the same parameters.
    params = replace(
        nominal,
        gain_db=vary("gain_db"),
        ripple_db=abs(vary("ripple_db")),
        psat_dbm=vary("psat_dbm"),
        oip2_dbm=vary("oip2_dbm"),
        oip3_dbm=vary("oip3_dbm"),
        noise_figure_db=vary("noise_figure_db"),
        ripple_phase_rad=float(rng.uniform(0, 2 * math.pi)),
        faults=faults,
    )
    return apply_faults(params)


def apply_faults(params: AmplifierParams) -> AmplifierParams:
    faults = params.faults
    return replace(
        params,
        gain_db=params.gain_db - (3.0 if DutFault.LOW_GAIN in faults else 0.0),
        oip2_dbm=params.oip2_dbm - (15.0 if DutFault.EXCESS_HARMONICS in faults else 0.0),
        oip3_dbm=params.oip3_dbm - (10.0 if DutFault.EXCESS_HARMONICS in faults else 0.0),
        psat_dbm=params.psat_dbm - (5.0 if DutFault.EARLY_COMPRESSION in faults else 0.0),
    )


@dataclass(frozen=True)
class Amplifier:
    """One simulated amplifier, implementing the :class:`~rftest.sim.rf.Dut` protocol."""

    serial: str
    params: AmplifierParams

    @classmethod
    def from_serial(
        cls, serial: str, lot_seed: int = 0, faults: frozenset[DutFault] = frozenset()
    ) -> Amplifier:
        return cls(serial, sample_params(serial, lot_seed, faults))

    # -- ground truth (used to validate the measurements, never by the harness) -----

    def small_signal_gain_db(self, freq_hz: float) -> float:
        p = self.params
        x = (freq_hz - p.center_hz) / (p.bandwidth_3db_hz / 2)
        rolloff = 10 * math.log10(1 + x ** (2 * p.rolloff_order))
        ripple = p.ripple_db * math.sin(
            2 * math.pi * (freq_hz - p.center_hz) / p.ripple_period_hz + p.ripple_phase_rad
        )
        return p.gain_db + ripple - rolloff

    def output_power_dbm(self, freq_hz: float, pin_dbm: float) -> float:
        """Fundamental output power with Rapp-model compression."""
        linear_dbm = pin_dbm + self.small_signal_gain_db(freq_hz)
        excess = RAPP_SMOOTHNESS * (linear_dbm - self.params.psat_dbm) / 10
        # log10(1 + 10**excess), written to stay finite for large excess.
        log_term = (
            excess + math.log10(1 + 10**-excess) if excess > 0 else math.log10(1 + 10**excess)
        )
        return linear_dbm - (10 / RAPP_SMOOTHNESS) * log_term

    def output_p1db_dbm(self) -> float:
        """Output power at 1 dB gain compression (closed form for the Rapp model)."""
        p = RAPP_SMOOTHNESS
        linear_minus_psat = (10 / p) * math.log10(10 ** (p / 10) - 1)
        return self.params.psat_dbm + linear_minus_psat - 1.0

    def harmonic_dbc(self, freq_hz: float, pin_dbm: float, order: int) -> float:
        """Harmonic level relative to the fundamental output, from the intercept points."""
        pout = self.output_power_dbm(freq_hz, pin_dbm)
        if order == 2:
            return pout - self.params.oip2_dbm
        if order == 3:
            return 2 * (pout - self.params.oip3_dbm)
        raise ValueError(f"harmonic order {order} not modelled")

    def output_noise_dbm_per_hz(self, freq_hz: float) -> float:
        return (
            THERMAL_NOISE_DBM_PER_HZ
            + self.params.noise_figure_db
            + self.small_signal_gain_db(freq_hz)
        )

    # -- what the analyzer sees -----------------------------------------------------

    def respond(self, stimulus: Stimulus) -> Spectrum:
        if DutFault.DEAD in self.params.faults:
            return Spectrum(noise_dbm_per_hz=THERMAL_NOISE_DBM_PER_HZ)
        noise = self.output_noise_dbm_per_hz(stimulus.freq_hz)
        if not stimulus.enabled:
            return Spectrum(noise_dbm_per_hz=noise)
        f, pin = stimulus.freq_hz, stimulus.power_dbm
        pout = self.output_power_dbm(f, pin)
        tones = (
            Tone(f, pout),
            Tone(2 * f, pout + self.harmonic_dbc(f, pin, 2)),
            Tone(3 * f, pout + self.harmonic_dbc(f, pin, 3)),
        )
        return Spectrum(tones=tones, noise_dbm_per_hz=noise)
