"""Spec file loading and validation."""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from rftest.spec import Limit, SpecError, load_spec, parse_spec

SPEC_PATH = Path(__file__).resolve().parents[2] / "specs" / "amplifier.yaml"


@pytest.fixture
def raw() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(SPEC_PATH.read_text())
    return data


def test_project_spec_loads() -> None:
    spec = load_spec(SPEC_PATH)
    assert spec.part_number == "SIM-AMP-2G0"
    assert spec.limit("gain_center") == Limit("gain_center", "dB", 19.0, 21.0)
    assert [lim.freq_hz for lim in spec.point_limits["gain_band"]] == [1.8e9, 2.0e9, 2.2e9]
    assert len(spec.sha256) == 64


def test_flatness_frequencies_cover_band_inclusive() -> None:
    freqs = load_spec(SPEC_PATH).flatness_frequencies()
    assert len(freqs) == 21
    assert freqs[0] == 1.8e9
    assert freqs[-1] == 2.2e9
    assert 2.0e9 in freqs


def _broken(raw: dict[str, Any], path: list[str], value: Any) -> dict[str, Any]:
    data = copy.deepcopy(raw)
    node = data
    for key in path[:-1]:
        node = node[key]
    if value is KeyError:
        del node[path[-1]]
    else:
        node[path[-1]] = value
    return data


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        (["band", "start_hz"], "1.8e9", "expected a number"),  # YAML 1.1 string trap
        (["limits", "gain_center", "max"], True, "expected a number"),
        (["limits", "gain_center", "min"], 22.0, "greater than max"),
        (["limits", "h2", "max"], KeyError, "at least one of min / max"),
        (["limits", "h2", "mx"], -30.0, "unknown keys"),
        (["limits", "h2", "unit"], "volts", "not one of"),
        (["limits", "gain_center"], KeyError, None),
        (["schema_version"], 2, "not supported"),
        (["band", "center_hz"], 3e9, "start_hz < center_hz < stop_hz"),
        (["conditions", "p1db", "stop_pin_dbm"], -40.0, "below stop_pin_dbm"),
        (["conditions", "p1db", "resolution_db"], 2.0, "resolution_db < coarse_step_db"),
        (["conditions", "flatness_points"], 1, "integer >= 2"),
        (["limits", "gain_band", "points"], [], "non-empty list"),
        (["conditions"], KeyError, "missing"),
    ],
)
def test_invalid_specs_are_rejected(
    raw: dict[str, Any], path: list[str], value: Any, message: str | None
) -> None:
    data = _broken(raw, path, value)
    if message is None:  # loads, but asking for the missing limit fails loudly
        with pytest.raises(SpecError, match="no limit named"):
            parse_spec(data).limit("gain_center")
        return
    with pytest.raises(SpecError, match=re.escape(message)):
        parse_spec(data)


def test_invalid_yaml_is_a_spec_error(tmp_path: Path) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text("limits: [unclosed")
    with pytest.raises(SpecError, match="not valid YAML"):
        load_spec(bad)


@pytest.mark.parametrize(
    ("low", "high", "value", "margin"),
    [
        (19.0, 21.0, 20.5, 0.5),
        (19.0, 21.0, 19.2, 0.2),
        (19.0, 21.0, 21.3, -0.3),
        (None, -35.0, -40.0, 5.0),
        (14.5, None, 14.0, -0.5),
    ],
)
def test_limit_margin(low: float | None, high: float | None, value: float, margin: float) -> None:
    limit = Limit("x", "dB", low, high)
    assert limit.margin(value) == pytest.approx(margin)
    assert limit.passes(value) is (margin >= 0)


def test_value_exactly_on_limit_passes() -> None:
    assert Limit("x", "dB", 19.0, 21.0).passes(21.0)
