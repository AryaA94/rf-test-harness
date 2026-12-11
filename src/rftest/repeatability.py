"""Measurement repeatability: test one unit N times and report the spread.

Each repetition runs the full test plan on the same DUT, with the generator
settings re-sent from scratch, so the spread includes everything the station
does between readings. Nothing is moved between repetitions (no reseating
of the unit), so this is repeatability, not a full gauge R&R.

For a parameter with both limits, the precision-to-tolerance ratio
``P/T = 6 sigma / (USL - LSL)`` says how much of the tolerance band the
measurement noise alone uses up. A common rule of thumb treats below 10 % as
good and above 30 % as not fit to judge that limit.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from rftest.measurements import Station
from rftest.results import BELOW_FLOOR_NOTE, Status, TestResult
from rftest.spec import Spec
from rftest.stats import ParamKey
from rftest.suite import run_dut


@dataclass(frozen=True)
class Repeatability:
    key: ParamKey
    unit: str
    low: float | None
    high: float | None
    n: int  # repetitions with a value (PASS or FAIL)
    n_error: int
    n_upper_bound: int  # readings that were only a noise-floor bound
    mean: float | None
    std: float | None  # sample standard deviation (ddof=1)
    spread: float | None  # max - min

    @property
    def pt_ratio(self) -> float | None:
        if self.std is None or self.low is None or self.high is None:
            return None
        return 6 * self.std / (self.high - self.low)


def repeat_dut(
    station: Station,
    spec: Spec,
    serial: str,
    repeats: int,
    progress: Callable[[int, int], None] | None = None,
) -> list[list[TestResult]]:
    """Run the test plan ``repeats`` times on the DUT in the fixture."""
    if repeats < 2:
        raise ValueError("repeatability needs at least 2 repetitions")
    runs = []
    for i in range(1, repeats + 1):
        station.forget_settings()  # re-send every setting, as a fresh test would
        runs.append(run_dut(station, spec, serial))
        if progress:
            progress(i, repeats)
    return runs


def repeatability(runs: list[list[TestResult]]) -> list[Repeatability]:
    """Spread of each parameter across repetitions, in test-plan order."""
    groups: dict[ParamKey, list[TestResult]] = defaultdict(list)
    for run in runs:
        for r in run:
            groups[ParamKey(r.test_name, r.freq_hz)].append(r)
    out = []
    for key, results in groups.items():
        measured = [r for r in results if r.status is not Status.ERROR and r.value is not None]
        values = np.array([r.value for r in measured], dtype=float)
        n = len(values)
        out.append(
            Repeatability(
                key=key,
                unit=results[0].unit,
                low=results[0].low,
                high=results[0].high,
                n=n,
                n_error=len(results) - n,
                n_upper_bound=sum(BELOW_FLOOR_NOTE in r.message for r in measured),
                mean=float(values.mean()) if n else None,
                std=float(values.std(ddof=1)) if n >= 2 else None,
                spread=float(values.max() - values.min()) if n else None,
            )
        )
    return out


def format_repeatability(rows: list[Repeatability]) -> str:
    header = (
        f"{'parameter':22} {'unit':4} {'n':>3} {'err':>3} {'mean':>8} "
        f"{'std':>7} {'max-min':>7} {'P/T':>6}"
    )
    lines = [header, "-" * len(header)]
    for r in rows:
        pt = "-" if r.pt_ratio is None else f"{r.pt_ratio:.1%}"
        flag = "  (noise-floor bound)" if r.n_upper_bound else ""
        lines.append(
            f"{r.key.label:22} {r.unit:4} {r.n:>3} {r.n_error:>3} {_f(r.mean, 8, 3)} "
            f"{_f(r.std, 7, 4)} {_f(r.spread, 7, 3)} {pt:>6}{flag}"
        )
    return "\n".join(lines)


def _f(value: float | None, width: int, digits: int) -> str:
    if value is None or not math.isfinite(value):
        return f"{'-':>{width}}"
    return f"{value:>{width}.{digits}f}"
