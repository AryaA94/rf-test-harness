"""Driver behaviour when the link misbehaves, using the simulator's fault injector."""

from __future__ import annotations

import pytest

from rftest.drivers import (
    InstrumentTimeoutError,
    MalformedResponseError,
    SignalGenerator,
)
from rftest.sim.server import Fault, FaultInjector, SimStation


@pytest.fixture
def faults(station: SimStation, generator: SignalGenerator) -> FaultInjector:
    generator.set_power(-7.0)
    return station.generator_server.faults


@pytest.mark.parametrize("kind", [Fault.DROP, Fault.GARBAGE, Fault.TRUNCATE, Fault.OVERRANGE])
def test_single_bad_reply_is_retried_and_correct_value_returned(
    generator: SignalGenerator, faults: FaultInjector, kind: Fault
) -> None:
    faults.inject(kind)
    assert generator.power_dbm() == -7.0
    assert generator.session.stats.retries == 1
    assert faults.pending == 0


def test_late_reply_is_discarded_not_used_for_next_query(
    generator: SignalGenerator, faults: FaultInjector
) -> None:
    generator.set_frequency(1.234e9)
    faults.inject(Fault.DELAY, delay_s=0.7)  # longer than the 0.5 s timeout
    assert generator.power_dbm() == -7.0  # retried after resync
    # Had the late "-7" reply stayed in the buffer, this would read it as a frequency.
    assert generator.frequency_hz() == 1.234e9


def test_persistent_timeout_raises_after_retries(
    generator: SignalGenerator, faults: FaultInjector
) -> None:
    faults.inject(Fault.DROP, count=50)
    with pytest.raises(InstrumentTimeoutError):
        generator.power_dbm()
    faults.clear()


def test_garbage_on_every_reply_raises_instead_of_hanging(
    generator: SignalGenerator, faults: FaultInjector
) -> None:
    faults.inject(Fault.GARBAGE, count=50)
    # Even the resync token comes back garbled, so the session gives up.
    with pytest.raises(MalformedResponseError) as info:
        generator.power_dbm()
    assert "could not resynchronise" in str(info.value.__notes__)
    faults.clear()


def test_two_garbled_replies_then_recovery(
    generator: SignalGenerator, faults: FaultInjector
) -> None:
    faults.inject(Fault.GARBAGE, count=1)
    faults.inject(Fault.OVERRANGE, count=1)
    # The first bad reply fails the query; the second hits the resync token,
    # which is retried with a fresh token. One retry of the query is enough.
    assert generator.power_dbm() == -7.0
    assert generator.session.stats.retries == 1
    assert faults.pending == 0
