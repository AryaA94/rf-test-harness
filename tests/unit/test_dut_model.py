"""The simulated amplifier model."""

from __future__ import annotations

import pytest

from rftest.sim.dut import Amplifier, AmplifierParams, DutFault, unit_rng
from rftest.sim.rf import Stimulus


def test_same_serial_gives_identical_unit() -> None:
    assert Amplifier.from_serial("SN0001", 7) == Amplifier.from_serial("SN0001", 7)


def test_different_serials_and_lots_differ() -> None:
    a = Amplifier.from_serial("SN0001", 7).params
    assert a != Amplifier.from_serial("SN0002", 7).params
    assert a != Amplifier.from_serial("SN0001", 8).params


def test_unit_rng_golden_values() -> None:
    # Pinned values: a run on another machine, OS or Python process must build the
    # same unit from the same serial. Python's hash() would fail this (it is salted).
    assert int(unit_rng("SN0001", 0).integers(0, 2**31)) == 1600325556
    assert Amplifier.from_serial("SN0001").params.gain_db == pytest.approx(19.853292, abs=1e-6)


def test_nominal_gain_at_centre() -> None:
    amp = Amplifier("NOM", AmplifierParams(ripple_db=0.0))
    assert amp.small_signal_gain_db(2e9) == pytest.approx(20.0)


def test_rolloff_is_3db_at_bandwidth_edge() -> None:
    amp = Amplifier("NOM", AmplifierParams(ripple_db=0.0))
    assert amp.small_signal_gain_db(2e9 + 350e6) == pytest.approx(20.0 - 3.0103, abs=1e-3)


def test_small_signal_region_is_linear() -> None:
    amp = Amplifier("NOM", AmplifierParams(ripple_db=0.0))
    assert amp.output_power_dbm(2e9, -40.0) == pytest.approx(-20.0, abs=1e-4)


def test_closed_form_p1db_matches_curve() -> None:
    amp = Amplifier("NOM", AmplifierParams(ripple_db=0.0))
    op1db = amp.output_p1db_dbm()
    assert op1db == pytest.approx(18.0 - 2.164, abs=1e-3)
    pin = op1db + 1.0 - 20.0  # input that would give op1db+1 without compression
    assert amp.output_power_dbm(2e9, pin) == pytest.approx(op1db, abs=1e-9)


def test_output_saturates_and_stays_finite() -> None:
    amp = Amplifier("NOM", AmplifierParams(ripple_db=0.0))
    out = [amp.output_power_dbm(2e9, pin) for pin in (0.0, 10.0, 20.0, 200.0)]
    assert out == sorted(out)
    assert out[-1] == pytest.approx(18.0, abs=1e-6)


def test_harmonic_slopes() -> None:
    amp = Amplifier("NOM", AmplifierParams(ripple_db=0.0))
    # 1 dB more drive in the linear region: H2 dBc rises 1 dB, H3 dBc rises 2 dB.
    h2a, h2b = (amp.harmonic_dbc(2e9, p, 2) for p in (-40.0, -39.0))
    h3a, h3b = (amp.harmonic_dbc(2e9, p, 3) for p in (-40.0, -39.0))
    assert h2b - h2a == pytest.approx(1.0, abs=1e-3)
    assert h3b - h3a == pytest.approx(2.0, abs=1e-3)
    with pytest.raises(ValueError, match="order 4"):
        amp.harmonic_dbc(2e9, -40.0, 4)


@pytest.mark.parametrize(
    ("fault", "field", "delta"),
    [
        (DutFault.LOW_GAIN, "gain_db", -3.0),
        (DutFault.EARLY_COMPRESSION, "psat_dbm", -5.0),
        (DutFault.EXCESS_HARMONICS, "oip3_dbm", -10.0),
        (DutFault.EXCESS_HARMONICS, "oip2_dbm", -15.0),
    ],
)
def test_faults_shift_parameters(fault: DutFault, field: str, delta: float) -> None:
    good = Amplifier.from_serial("SN1", 0).params
    bad = Amplifier.from_serial("SN1", 0, frozenset({fault})).params
    assert getattr(bad, field) - getattr(good, field) == pytest.approx(delta)


def test_respond_produces_fundamental_and_harmonics() -> None:
    amp = Amplifier.from_serial("SN1")
    spectrum = amp.respond(Stimulus(2e9, -20.0, True))
    assert [t.freq_hz for t in spectrum.tones] == [2e9, 4e9, 6e9]
    assert spectrum.tones[0].power_dbm == pytest.approx(amp.output_power_dbm(2e9, -20.0))


def test_output_off_and_dead_unit_give_only_noise() -> None:
    amp = Amplifier.from_serial("SN1")
    assert amp.respond(Stimulus(2e9, -20.0, False)).tones == ()
    dead = Amplifier.from_serial("SN1", faults=frozenset({DutFault.DEAD}))
    assert dead.respond(Stimulus(2e9, -20.0, True)).tones == ()


def test_noise_density_includes_gain_and_nf() -> None:
    amp = Amplifier("NOM", AmplifierParams(ripple_db=0.0))
    assert amp.output_noise_dbm_per_hz(2e9) == pytest.approx(-174 + 4 + 20)
