"""Fleet statistics, checked against hand-computed values."""

from __future__ import annotations

import math

import pytest

from rftest.results import BELOW_FLOOR_NOTE, TestResult
from rftest.spec import Limit
from rftest.stats import (
    capability,
    dut_summaries,
    format_table,
    overall_yield,
    parameter_stats,
)

TWO_SIDED = Limit("gain_center", "dB", 19.0, 21.0)
UPPER_ONLY = Limit("h3", "dBc", None, -48.0)
LOWER_ONLY = Limit("op1db", "dBm", 14.5, None)


def test_capability_two_sided_by_hand() -> None:
    # mean 20.2, sigma 0.2: Cp = 2 / 1.2 = 1.667, Cpk = min(0.8, 1.2) / 0.6 = 1.333
    cp, cpk = capability(20.2, 0.2, 19.0, 21.0)
    assert cp == pytest.approx(2 / 1.2)
    assert cpk == pytest.approx(0.8 / 0.6)


def test_capability_one_sided() -> None:
    assert capability(-54.0, 2.0, None, -48.0) == (None, pytest.approx(1.0))  # (USL-mean)/3s
    assert capability(15.7, 0.4, 14.5, None) == (None, pytest.approx(1.0))  # (mean-LSL)/3s


def test_capability_off_centre_cpk_below_cp() -> None:
    cp, cpk = capability(20.9, 0.1, 19.0, 21.0)
    assert cp is not None
    assert cpk is not None
    assert cpk < cp
    assert cpk == pytest.approx(0.1 / 0.3)


def test_capability_mean_outside_limits_is_negative() -> None:
    _, cpk = capability(21.5, 0.25, 19.0, 21.0)
    assert cpk == pytest.approx(-0.5 / 0.75)


def test_capability_undefined_for_zero_spread() -> None:
    assert capability(20.0, 0.0, 19.0, 21.0) == (None, None)


def test_parameter_stats_by_hand() -> None:
    values = [19.8, 20.0, 20.2, 21.4]  # the last one fails
    results = [TestResult.evaluate(f"SN{i}", TWO_SIDED, v) for i, v in enumerate(values)]
    results.append(TestResult.error("SN9", TWO_SIDED, "timeout"))
    (p,) = parameter_stats(results)
    mean = sum(values) / 4
    std = math.sqrt(sum((v - mean) ** 2 for v in values) / 3)
    assert (p.n_total, p.n_measured, p.n_pass, p.n_fail, p.n_error) == (5, 4, 3, 1, 1)
    assert p.mean == pytest.approx(mean)
    assert p.std == pytest.approx(std)
    assert p.yield_fraction == pytest.approx(3 / 5)  # the ERROR counts as not passed
    assert p.cpk == pytest.approx(min(21 - mean, mean - 19) / (3 * std))
    assert (p.minimum, p.maximum) == (19.8, 21.4)
    assert p.normality_p is not None


def test_parameters_are_split_by_frequency() -> None:
    a = Limit("gain_band", "dB", 18.5, 21.5, 1.8e9)
    b = Limit("gain_band", "dB", 18.5, 21.5, 2.2e9)
    results = [TestResult.evaluate("SN1", a, 20.0), TestResult.evaluate("SN1", b, 19.0)]
    labels = [p.key.label for p in parameter_stats(results)]
    assert labels == ["gain_band@1800MHz", "gain_band@2200MHz"]


def test_single_value_has_no_spread_or_capability() -> None:
    (p,) = parameter_stats([TestResult.evaluate("SN1", UPPER_ONLY, -50.0)])
    assert p.std is None
    assert p.cpk is None
    assert p.normality_p is None


def test_upper_bounds_are_counted() -> None:
    results = [
        TestResult.evaluate("SN1", UPPER_ONLY, -60.0, BELOW_FLOOR_NOTE),
        TestResult.evaluate("SN2", UPPER_ONLY, -55.0),
    ]
    (p,) = parameter_stats(results)
    assert p.n_upper_bound == 1


def test_dut_summaries_and_overall_yield() -> None:
    results = [
        TestResult.evaluate("SN1", TWO_SIDED, 20.0),
        TestResult.evaluate("SN1", LOWER_ONLY, 15.0),
        TestResult.evaluate("SN2", TWO_SIDED, 18.0),
        TestResult.error("SN2", LOWER_ONLY, "x"),
        TestResult.evaluate("SN3", TWO_SIDED, 20.5),
    ]
    summaries = {s.serial: s for s in dut_summaries(results)}
    assert summaries["SN1"].passed
    assert summaries["SN2"].failed_tests == ("gain_center",)
    assert summaries["SN2"].error_tests == ("op1db",)
    assert overall_yield(list(summaries.values())) == pytest.approx(2 / 3)
    assert math.isnan(overall_yield([]))


def test_format_table_lists_every_parameter() -> None:
    results = [TestResult.evaluate(f"SN{i}", TWO_SIDED, 20 + i / 10) for i in range(5)]
    table = format_table(parameter_stats(results))
    assert "gain_center" in table
    assert "100.0%" in table
