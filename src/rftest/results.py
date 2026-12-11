"""One test outcome: measured value, limits, margin and status."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum

from rftest.spec import Limit

# Message on a result whose value is only an upper bound (signal under the noise floor).
BELOW_FLOOR_NOTE = "below noise floor; value is an upper bound"


class Status(StrEnum):
    PASS = "PASS"  # measured, inside limits
    FAIL = "FAIL"  # measured, outside limits: the DUT is bad
    ERROR = "ERROR"  # not measured: the result is unknown, never counted as a pass


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


@dataclass(frozen=True)
class TestResult:
    dut_serial: str
    test_name: str
    status: Status
    unit: str
    value: float | None
    low: float | None
    high: float | None
    margin: float | None
    freq_hz: float | None = None
    message: str = ""
    timestamp: str = field(default_factory=_now)

    __test__ = False  # not a pytest test class

    @classmethod
    def evaluate(cls, serial: str, limit: Limit, value: float, message: str = "") -> TestResult:
        """Compare a measured value with its limit. A non-finite value is an ERROR."""
        if not math.isfinite(value):
            return cls.error(serial, limit, f"non-finite measured value {value!r}")
        margin = limit.margin(value)
        return cls(
            dut_serial=serial,
            test_name=limit.name,
            status=Status.PASS if margin >= 0 else Status.FAIL,
            unit=limit.unit,
            value=value,
            low=limit.low,
            high=limit.high,
            margin=margin,
            freq_hz=limit.freq_hz,
            message=message,
        )

    @classmethod
    def error(cls, serial: str, limit: Limit, message: str) -> TestResult:
        return cls(
            dut_serial=serial,
            test_name=limit.name,
            status=Status.ERROR,
            unit=limit.unit,
            value=None,
            low=limit.low,
            high=limit.high,
            margin=None,
            freq_hz=limit.freq_hz,
            message=message,
        )

    @property
    def label(self) -> str:
        """Test name with frequency for per-frequency tests, e.g. ``gain_band@1800MHz``."""
        if self.freq_hz is None:
            return self.test_name
        return f"{self.test_name}@{self.freq_hz / 1e6:.0f}MHz"

    def describe(self) -> str:
        bounds = f"[{_fmt(self.low)}, {_fmt(self.high)}] {self.unit}"
        if self.status is Status.ERROR:
            return f"{self.dut_serial} {self.label}: ERROR ({self.message}); limits {bounds}"
        note = f"; {self.message}" if self.message else ""
        return (
            f"{self.dut_serial} {self.label}: {self.status} {self.value:.3f} {self.unit}, "
            f"limits {bounds}, margin {self.margin:+.3f}{note}"
        )


def _fmt(bound: float | None) -> str:
    return "-" if bound is None else f"{bound:g}"
