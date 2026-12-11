"""Fleet statistics per test parameter: yield, mean, spread and process capability.

Definitions (sample standard deviation, ``ddof=1``):

* yield = units that passed / units tested (ERROR counts as not passed)
* Cp  = (USL - LSL) / (6 sigma), only when both limits exist
* Cpk = min(USL - mean, mean - LSL) / (3 sigma); with one limit, the
  one-sided index (Cpu or Cpl) for that limit.

Cp and Cpk assume a stable process with normally distributed values. The
Shapiro-Wilk p-value is reported alongside so a reader can see when that
assumption is doubtful (for example when faulty units are mixed in).
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass

import numpy as np
from scipy import stats as sps

from rftest.results import BELOW_FLOOR_NOTE, Status, TestResult


@dataclass(frozen=True)
class ParamKey:
    test_name: str
    freq_hz: float | None

    @property
    def label(self) -> str:
        if self.freq_hz is None:
            return self.test_name
        return f"{self.test_name}@{self.freq_hz / 1e6:.0f}MHz"


@dataclass(frozen=True)
class ParamStats:
    key: ParamKey
    unit: str
    low: float | None
    high: float | None
    n_total: int
    n_measured: int  # PASS + FAIL
    n_pass: int
    n_fail: int
    n_error: int
    n_upper_bound: int  # measured values that are only upper bounds
    mean: float | None
    std: float | None
    minimum: float | None
    maximum: float | None
    cp: float | None
    cpk: float | None
    normality_p: float | None
    values: tuple[float, ...]

    @property
    def yield_fraction(self) -> float:
        return self.n_pass / self.n_total if self.n_total else math.nan


def capability(
    mean: float, std: float, low: float | None, high: float | None
) -> tuple[float | None, float | None]:
    """Return (Cp, Cpk). Cp is None for one-sided limits; both None if std is 0."""
    if std <= 0 or not math.isfinite(std):
        return None, None
    cp = (high - low) / (6 * std) if low is not None and high is not None else None
    sides = []
    if high is not None:
        sides.append((high - mean) / (3 * std))
    if low is not None:
        sides.append((mean - low) / (3 * std))
    return cp, min(sides) if sides else None


def parameter_stats(results: list[TestResult]) -> list[ParamStats]:
    """Statistics for every (test, frequency) parameter, in first-seen order."""
    groups: dict[ParamKey, list[TestResult]] = defaultdict(list)
    for r in results:
        groups[ParamKey(r.test_name, r.freq_hz)].append(r)

    out = []
    for key, rows in groups.items():
        measured = [r for r in rows if r.status is not Status.ERROR and r.value is not None]
        values = np.array([r.value for r in measured], dtype=float)
        n = len(values)
        mean = float(values.mean()) if n else None
        std = float(values.std(ddof=1)) if n >= 2 else None
        cp = cpk = None
        if mean is not None and std is not None:
            cp, cpk = capability(mean, std, rows[0].low, rows[0].high)
        normality = None
        if 3 <= n <= 5000 and std:
            normality = float(sps.shapiro(values).pvalue)
        out.append(
            ParamStats(
                key=key,
                unit=rows[0].unit,
                low=rows[0].low,
                high=rows[0].high,
                n_total=len(rows),
                n_measured=n,
                n_pass=sum(r.status is Status.PASS for r in rows),
                n_fail=sum(r.status is Status.FAIL for r in rows),
                n_error=sum(r.status is Status.ERROR for r in rows),
                n_upper_bound=sum(r.message == BELOW_FLOOR_NOTE for r in measured),
                mean=mean,
                std=std,
                minimum=float(values.min()) if n else None,
                maximum=float(values.max()) if n else None,
                cp=cp,
                cpk=cpk,
                normality_p=normality,
                values=tuple(float(v) for v in values),
            )
        )
    return out


@dataclass(frozen=True)
class DutSummary:
    serial: str
    passed: bool
    failed_tests: tuple[str, ...]  # labels of FAIL results
    error_tests: tuple[str, ...]  # labels of ERROR results


def dut_summaries(results: list[TestResult]) -> list[DutSummary]:
    by_dut: dict[str, list[TestResult]] = defaultdict(list)
    for r in results:
        by_dut[r.dut_serial].append(r)
    return [
        DutSummary(
            serial=serial,
            passed=all(r.status is Status.PASS for r in rows),
            failed_tests=tuple(r.label for r in rows if r.status is Status.FAIL),
            error_tests=tuple(r.label for r in rows if r.status is Status.ERROR),
        )
        for serial, rows in by_dut.items()
    ]


def overall_yield(summaries: list[DutSummary]) -> float:
    """Fraction of units that passed every test."""
    return sum(s.passed for s in summaries) / len(summaries) if summaries else math.nan


def format_table(params: list[ParamStats]) -> str:
    """Plain-text summary table for the terminal."""
    header = (
        f"{'parameter':22} {'unit':4} {'LSL':>7} {'USL':>7} {'n':>4} {'mean':>8} "
        f"{'std':>6} {'yield':>7} {'Cp':>5} {'Cpk':>5} {'SW p':>6}"
    )
    lines = [header, "-" * len(header)]
    for p in params:
        lines.append(
            f"{p.key.label:22} {p.unit:4} {_num(p.low, 7, 2)} {_num(p.high, 7, 2)} "
            f"{p.n_measured:>4} {_num(p.mean, 8, 3)} {_num(p.std, 6, 3)} "
            f"{p.yield_fraction:>7.1%} {_num(p.cp, 5, 2)} {_num(p.cpk, 5, 2)} "
            f"{_num(p.normality_p, 6, 3)}"
        )
    return "\n".join(lines)


def _num(value: float | None, width: int, digits: int) -> str:
    return f"{'-':>{width}}" if value is None else f"{value:>{width}.{digits}f}"
