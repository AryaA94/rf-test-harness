"""Instrument base class and the two drivers the harness uses."""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar, Self

import pyvisa

from rftest.drivers.errors import (
    InstrumentConnectionError,
    MalformedResponseError,
    OutOfRangeError,
    VerificationError,
)
from rftest.drivers.scpi import RetryPolicy, ScpiSession
from rftest.drivers.transport import VisaTransport


@dataclass(frozen=True)
class Identity:
    """Parsed ``*IDN?`` reply: manufacturer, model, serial number, firmware."""

    manufacturer: str
    model: str
    serial: str
    firmware: str

    @classmethod
    def parse(cls, text: str) -> Identity:
        fields = [f.strip() for f in text.split(",")]
        if len(fields) != 4 or not all(fields[:2]):
            raise MalformedResponseError(f"*IDN? reply does not have 4 fields: {text!r}")
        return cls(*fields)

    def __str__(self) -> str:
        return f"{self.manufacturer},{self.model},{self.serial},{self.firmware}"


class Instrument:
    """Common behaviour: connect and identify, reset, error checking, cleanup.

    Subclasses list the models they know how to drive in ``SUPPORTED_MODELS``;
    connecting to anything else fails early instead of sending commands the
    instrument may interpret differently.
    """

    SUPPORTED_MODELS: ClassVar[tuple[str, ...]] = ()

    def __init__(self, session: ScpiSession) -> None:
        self.session = session
        self._identity: Identity | None = None

    @classmethod
    def open(
        cls,
        resource_name: str,
        *,
        timeout_s: float = 2.0,
        retry: RetryPolicy | None = None,
        resource_manager: pyvisa.ResourceManager | None = None,
    ) -> Self:
        transport = VisaTransport(resource_name, timeout_s, resource_manager)
        instrument = cls(ScpiSession(transport, name=cls.__name__, retry=retry))
        try:
            instrument.connect()
        except Exception:
            transport.close()
            raise
        return instrument

    def connect(self) -> None:
        """Flush the link, identify the instrument and clear its status."""
        self.session.transport.clear()
        identity = Identity.parse(self.session.query("*IDN?"))
        if self.SUPPORTED_MODELS and identity.model not in self.SUPPORTED_MODELS:
            raise InstrumentConnectionError(
                f"{type(self).__name__} does not support model {identity.model!r} "
                f"(expected one of {', '.join(self.SUPPORTED_MODELS)})"
            )
        self._identity = identity
        self.session.command("*CLS", idempotent=False)

    @property
    def identity(self) -> Identity:
        if self._identity is None:
            raise InstrumentConnectionError("not connected")
        return self._identity

    def reset(self) -> None:
        """Return to a known state: ``*RST`` then ``*CLS``, wait, check errors."""
        self.session.command("*RST;*CLS")

    def close(self) -> None:
        self.session.transport.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def _check_range(name: str, value: float, low: float, high: float, unit: str) -> None:
    if not low <= value <= high:
        raise OutOfRangeError(f"{name} {value:g} {unit} outside [{low:g}, {high:g}] {unit}")


class SignalGenerator(Instrument):
    """CW signal generator. Settings are range-checked before sending and read back after."""

    SUPPORTED_MODELS = ("SG-6000",)
    FREQ_RANGE_HZ = (9e3, 6e9)
    POWER_RANGE_DBM = (-130.0, 20.0)

    def __init__(self, session: ScpiSession, power_limit_dbm: float | None = None) -> None:
        super().__init__(session)
        # Software limit below the instrument maximum, to protect the DUT.
        self.power_limit_dbm = power_limit_dbm

    def set_frequency(self, freq_hz: float, *, verify: bool = True) -> None:
        _check_range("frequency", freq_hz, *self.FREQ_RANGE_HZ, "Hz")
        self.session.command(f"FREQ {freq_hz:.3f}")
        if verify:
            readback = self.frequency_hz()
            if abs(readback - freq_hz) > max(0.01, 1e-9 * freq_hz):
                raise VerificationError(f"frequency set to {freq_hz} Hz, reads back {readback}")

    def frequency_hz(self) -> float:
        return self.session.query_float("FREQ?", low=0.0, high=self.FREQ_RANGE_HZ[1])

    def set_power(self, power_dbm: float, *, verify: bool = True) -> None:
        low, high = self.POWER_RANGE_DBM
        if self.power_limit_dbm is not None:
            high = min(high, self.power_limit_dbm)
        _check_range("power", power_dbm, low, high, "dBm")
        self.session.command(f"POW {power_dbm:.3f}")
        if verify:
            readback = self.power_dbm()
            if abs(readback - power_dbm) > 0.005:
                raise VerificationError(f"power set to {power_dbm} dBm, reads back {readback}")

    def power_dbm(self) -> float:
        return self.session.query_float("POW?", low=-200.0, high=50.0)

    def set_output(self, enabled: bool) -> None:
        self.session.command(f"OUTP {'ON' if enabled else 'OFF'}")
        if self.output_enabled() != enabled:
            raise VerificationError(f"output state did not change to {enabled}")

    def output_enabled(self) -> bool:
        return self.session.query_bool("OUTP?")


@dataclass(frozen=True)
class Marker:
    freq_hz: float
    level_dbm: float


MAX_SWEEP_TIME_S = 1000.0


class SpectrumAnalyzer(Instrument):
    """Swept spectrum analyzer: configure, single sweep, read the peak marker."""

    SUPPORTED_MODELS = ("SA-7000",)
    _sweep_time_s: float | None = None
    # False: block on *OPC? until the sweep ends. True: poll *ESR? (see run_polled).
    poll_sweeps: bool = False
    FREQ_RANGE_HZ = (9e3, 7.5e9)
    SPAN_RANGE_HZ = (100.0, 7.5e9)
    RBW_RANGE_HZ = (10.0, 10e6)
    LEVEL_PLAUSIBLE_DBM = (-250.0, 50.0)

    def configure(self, center_hz: float, span_hz: float, rbw_hz: float | None = None) -> None:
        _check_range("center frequency", center_hz, *self.FREQ_RANGE_HZ, "Hz")
        _check_range("span", span_hz, *self.SPAN_RANGE_HZ, "Hz")
        self.session.command(f"FREQ:CENT {center_hz:.3f}")
        self.session.command(f"FREQ:SPAN {span_hz:.3f}")
        if rbw_hz is not None:
            _check_range("RBW", rbw_hz, *self.RBW_RANGE_HZ, "Hz")
            self.session.command(f"BAND {rbw_hz:.3f}")
        self._sweep_time_s = self.sweep_time_s()

    def sweep_time_s(self) -> float:
        """Sweep time the analyzer has coupled to the current span and RBW."""
        return self.session.query_float("SWE:TIME?", low=0.0, high=MAX_SWEEP_TIME_S)

    def single_sweep(self) -> None:
        """Start a sweep and wait until it has completed.

        The wait is sized from the sweep time (twice it, plus the I/O timeout),
        so a long sweep is not cut off and a lost reply is noticed soon. With
        ``poll_sweeps`` the wait polls the status register instead of blocking.
        """
        if self._sweep_time_s is None:
            self._sweep_time_s = self.sweep_time_s()
        timeout = self.session.transport.timeout_s + 2 * self._sweep_time_s
        if self.poll_sweeps:
            self.session.run_polled(
                "INIT",
                deadline_s=timeout,
                max_interval_s=min(0.05, max(0.001, self._sweep_time_s / 5)),
            )
        else:
            self.session.command("INIT", timeout_s=timeout)

    def peak(self) -> Marker:
        """Put the marker on the highest point of the last sweep and read it."""
        self.session.command("CALC:MARK:MAX")
        freq = self.session.query_float("CALC:MARK:X?", low=0.0, high=self.FREQ_RANGE_HZ[1])
        level = self.session.query_float(
            "CALC:MARK:Y?", low=self.LEVEL_PLAUSIBLE_DBM[0], high=self.LEVEL_PLAUSIBLE_DBM[1]
        )
        return Marker(freq, level)

    def measure_peak(self, center_hz: float, span_hz: float, rbw_hz: float | None = None) -> Marker:
        self.configure(center_hz, span_hz, rbw_hz)
        self.single_sweep()
        return self.peak()

    def channel_power_dbm(self) -> float:
        """Total power within the current span (``MEAS:POW?``)."""
        return self.session.query_float(
            "MEAS:POW?", low=self.LEVEL_PLAUSIBLE_DBM[0], high=self.LEVEL_PLAUSIBLE_DBM[1]
        )
