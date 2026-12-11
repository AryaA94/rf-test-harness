"""Signal representation shared by the simulated instruments and DUT models.

A signal at a port is a list of discrete tones plus a white noise floor.
This is far simpler than a real waveform, but it is enough for the
measurements in this project: tone power, harmonics and noise floor.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Protocol

THERMAL_NOISE_DBM_PER_HZ = -174.0  # kTB at 290 K


def dbm_to_mw(dbm: float) -> float:
    return float(10.0 ** (dbm / 10.0))


def mw_to_dbm(mw: float) -> float:
    return 10.0 * math.log10(mw) if mw > 0 else -math.inf


@dataclass(frozen=True)
class Tone:
    freq_hz: float
    power_dbm: float


@dataclass(frozen=True)
class Spectrum:
    tones: tuple[Tone, ...] = ()
    noise_dbm_per_hz: float = THERMAL_NOISE_DBM_PER_HZ

    def tones_in(self, low_hz: float, high_hz: float) -> list[Tone]:
        return [t for t in self.tones if low_hz <= t.freq_hz <= high_hz]


@dataclass(frozen=True)
class Stimulus:
    """What the signal generator is putting out."""

    freq_hz: float
    power_dbm: float
    enabled: bool


class Dut(Protocol):
    """Anything that turns a single-tone stimulus into an output spectrum."""

    @property
    def serial(self) -> str: ...

    def respond(self, stimulus: Stimulus) -> Spectrum: ...


@dataclass(frozen=True)
class Cable:
    """Coaxial cable loss: connectors, plus conductor loss rising as the square
    root of frequency (skin effect) and dielectric loss rising linearly."""

    connector_db: float = 0.0
    db_at_1ghz: float = 0.0
    db_per_ghz: float = 0.0

    def loss_db(self, freq_hz: float) -> float:
        ghz = freq_hz / 1e9
        return self.connector_db + self.db_at_1ghz * math.sqrt(ghz) + self.db_per_ghz * ghz


NO_CABLE = Cable()


@dataclass
class ThroughDut:
    """A plain cable: fixed loss, no distortion. Used to test the drivers alone."""

    loss_db: float = 0.0
    serial: str = "THRU"
    noise_dbm_per_hz: float = field(default=THERMAL_NOISE_DBM_PER_HZ)

    def respond(self, stimulus: Stimulus) -> Spectrum:
        if not stimulus.enabled:
            return Spectrum(noise_dbm_per_hz=self.noise_dbm_per_hz)
        tone = Tone(stimulus.freq_hz, stimulus.power_dbm - self.loss_db)
        return Spectrum(tones=(tone,), noise_dbm_per_hz=self.noise_dbm_per_hz)
