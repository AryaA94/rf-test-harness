from __future__ import annotations

import statistics

import pytest

from rftest.repeatability import format_repeatability, repeatability
from rftest.results import BELOW_FLOOR_NOTE, TestResult
from rftest.spec import Limit

GAIN = Limit("gain_center", "dB", 19.0, 21.0)
H2 = Limit("h2", "dBc", None, -35.0)


def test_spread_statistics_and_pt_ratio() -> None:
    values = [20.00, 20.02, 19.98, 20.01, 19.99]
    runs = [[TestResult.evaluate("SN1", GAIN, v)] for v in values]
    (row,) = repeatability(runs)
    assert row.n == 5
    assert row.n_error == 0
    assert row.mean == pytest.approx(statistics.mean(values))
    assert row.std == pytest.approx(statistics.stdev(values))
    assert row.spread == pytest.approx(0.04)
    assert row.pt_ratio == pytest.approx(6 * statistics.stdev(values) / 2.0)


def test_errors_are_counted_not_averaged() -> None:
    runs = [
        [TestResult.evaluate("SN1", GAIN, 20.0)],
        [TestResult.error("SN1", GAIN, "InstrumentTimeoutError: lost")],
        [TestResult.evaluate("SN1", GAIN, 20.1)],
    ]
    (row,) = repeatability(runs)
    assert (row.n, row.n_error) == (2, 1)
    assert row.mean == pytest.approx(20.05)


def test_one_sided_limit_has_no_pt_and_floor_readings_are_flagged() -> None:
    runs = [[TestResult.evaluate("SN1", H2, -60.0, BELOW_FLOOR_NOTE)] for _ in range(3)]
    (row,) = repeatability(runs)
    assert row.pt_ratio is None
    assert row.n_upper_bound == 3
    assert "noise-floor bound" in format_repeatability([row])


def test_single_value_has_no_std() -> None:
    (row,) = repeatability([[TestResult.evaluate("SN1", GAIN, 20.0)]])
    assert row.std is None
    assert row.pt_ratio is None
    assert "-" in format_repeatability([row])
