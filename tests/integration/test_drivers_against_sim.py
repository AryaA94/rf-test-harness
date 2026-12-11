"""Drivers talking to the simulators through real pyvisa-py sockets."""

from __future__ import annotations

import pytest

from rftest.drivers import (
    InstrumentConnectionError,
    OutOfRangeError,
    ScpiErrorQueueError,
    SignalGenerator,
    SpectrumAnalyzer,
)
from rftest.sim.instruments import SimBench
from rftest.sim.server import SimStation


def test_identify_both_instruments(generator: SignalGenerator, analyzer: SpectrumAnalyzer) -> None:
    assert generator.identity.manufacturer == "SimRF"
    assert generator.identity.model == "SG-6000"
    assert analyzer.identity.model == "SA-7000"


def test_set_and_read_back_frequency_and_power(generator: SignalGenerator) -> None:
    generator.reset()
    generator.set_frequency(2.45e9)
    generator.set_power(-12.5)
    generator.set_output(True)
    assert generator.frequency_hz() == 2.45e9
    assert generator.power_dbm() == -12.5
    assert generator.output_enabled() is True


def test_measure_tone_through_cable(generator: SignalGenerator, analyzer: SpectrumAnalyzer) -> None:
    generator.reset()
    analyzer.reset()
    generator.set_frequency(1.8e9)
    generator.set_power(-20.0)
    generator.set_output(True)
    marker = analyzer.measure_peak(center_hz=1.8e9, span_hz=1e6, rbw_hz=10e3)
    assert marker.freq_hz == pytest.approx(1.8e9, abs=2e3)
    assert marker.level_dbm == pytest.approx(-20.0, abs=0.1)


def test_channel_power(generator: SignalGenerator, analyzer: SpectrumAnalyzer) -> None:
    generator.set_frequency(1e9)
    generator.set_power(-30.0)
    generator.set_output(True)
    analyzer.configure(1e9, 1e6)
    assert analyzer.channel_power_dbm() == pytest.approx(-30.0, abs=0.1)


def test_instrument_error_is_raised_and_queue_left_empty(generator: SignalGenerator) -> None:
    with pytest.raises(ScpiErrorQueueError) as info:
        generator.session.command("FREQ:BOGUS 1")
    assert info.value.errors[0].code == -113
    assert generator.session.read_errors() == []


def test_out_of_range_setting_refused_before_sending(generator: SignalGenerator) -> None:
    writes_before = generator.session.stats.writes
    with pytest.raises(OutOfRangeError):
        generator.set_frequency(10e9)
    assert generator.session.stats.writes == writes_before


def test_out_of_range_reaching_instrument_is_reported(generator: SignalGenerator) -> None:
    # Bypass the driver's own range check to prove the instrument-side check works too.
    with pytest.raises(ScpiErrorQueueError) as info:
        generator.session.command("POW 30")
    assert info.value.errors[0].code == -222


def test_software_power_limit(generator: SignalGenerator) -> None:
    generator.power_limit_dbm = 0.0
    with pytest.raises(OutOfRangeError):
        generator.set_power(5.0)


def test_wrong_model_is_refused(station: SimStation) -> None:
    with pytest.raises(InstrumentConnectionError, match="does not support"):
        SignalGenerator.open(station.analyzer_server.resource_name, timeout_s=0.5)


def test_nothing_listening_is_a_connection_error() -> None:
    with pytest.raises(InstrumentConnectionError):
        SignalGenerator.open("TCPIP0::127.0.0.1::1::SOCKET", timeout_s=0.5)


def test_sweep_longer_than_io_timeout_still_completes() -> None:
    # Real-time simulator: span 10 MHz at RBW 10 kHz is a 0.25 s sweep, longer
    # than the 0.1 s I/O timeout. The *OPC? wait is sized from SWE:TIME?.
    with (
        SimStation.start(SimBench.create(time_scale=1.0), latency_s=0.0) as sim,
        SpectrumAnalyzer.open(sim.analyzer_server.resource_name, timeout_s=0.1) as sa,
    ):
        sa.configure(1e9, 10e6, 10e3)
        assert sa.sweep_time_s() == pytest.approx(0.25)
        sa.single_sweep()
        assert sa.session.stats.timeouts == 0
