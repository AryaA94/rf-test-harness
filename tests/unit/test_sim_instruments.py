"""Simulated generator and analyzer, driven directly without sockets."""

from __future__ import annotations

import pytest

from rftest.sim.instruments import SimBench
from rftest.sim.rf import ThroughDut


def _bench(loss_db: float = 0.0) -> SimBench:
    return SimBench.create(ThroughDut(loss_db=loss_db), seed=7, time_scale=0)


def test_tone_through_cable_is_measured_at_set_level() -> None:
    bench = _bench(loss_db=1.5)
    bench.generator.handle_line("FREQ 2 GHz;POW -10;OUTP ON")
    sa = bench.analyzer
    sa.handle_line("FREQ:CENT 2 GHz;FREQ:SPAN 1 MHz;INIT;*WAI;CALC:MARK:MAX")
    freq = float(sa.handle_line("CALC:MARK:X?") or "nan")
    level = float(sa.handle_line("CALC:MARK:Y?") or "nan")
    assert freq == pytest.approx(2e9, abs=1e3)
    assert level == pytest.approx(-11.5, abs=0.1)


def test_output_off_shows_only_noise() -> None:
    bench = _bench()
    bench.generator.handle_line("FREQ 2 GHz;POW 0")
    bench.analyzer.handle_line("FREQ:CENT 2 GHz;FREQ:SPAN 1 MHz;INIT;*WAI;CALC:MARK:MAX")
    level = float(bench.analyzer.handle_line("CALC:MARK:Y?") or "nan")
    assert level < -90


def test_marker_before_any_sweep_is_a_stale_data_error() -> None:
    sa = _bench().analyzer
    assert sa.handle_line("CALC:MARK:MAX") is None
    assert sa.handle_line("SYST:ERR?") == '-230,"Data corrupt or stale;no completed sweep"'


def test_marker_while_sweep_running_is_stale() -> None:
    bench = SimBench.create(seed=1, time_scale=1.0)
    sa = bench.analyzer
    sa.handle_line("FREQ:SPAN 1 GHz;BAND 1 kHz")  # very slow sweep
    sa.handle_line("INIT;CALC:MARK:MAX")
    assert (sa.handle_line("SYST:ERR?") or "").startswith("-230")


def test_sweep_time_follows_span_over_rbw_squared() -> None:
    sa = _bench().analyzer
    sa.handle_line("FREQ:SPAN 100 MHz;BAND 10 kHz")
    assert sa.sweep_time_s == pytest.approx(2.5 * 100e6 / 10e3**2)


def test_generator_rejects_out_of_range_frequency() -> None:
    sg = _bench().generator
    sg.handle_line("FREQ 7 GHz")
    assert (sg.handle_line("SYST:ERR?") or "").startswith("-222")
    assert float(sg.handle_line("FREQ?") or "nan") == 1e9  # unchanged


def test_reset_restores_defaults() -> None:
    sg = _bench().generator
    sg.handle_line("FREQ 3 GHz;POW 5;OUTP ON;*RST")
    assert sg.handle_line("FREQ?;POW?;OUTP?") == "+1.00000000000E+09;-2.00000000000E+01;0"


def test_unsettled_generator_reads_low() -> None:
    """Measuring before the source has settled gives a wrong (low) level."""
    bench = SimBench.create(ThroughDut(), seed=3, time_scale=1.0)
    bench.generator.FREQ_SETTLE_S = 10.0
    bench.generator.handle_line("POW 0;OUTP ON;FREQ 2 GHz")
    sa = bench.analyzer
    sa.handle_line("FREQ:CENT 2 GHz;FREQ:SPAN 1 MHz;INIT")
    sa._busy_until = 0  # skip waiting for the sweep itself
    sa.handle_line("CALC:MARK:MAX")
    level = float(sa.handle_line("CALC:MARK:Y?") or "nan")
    assert level < -0.9
