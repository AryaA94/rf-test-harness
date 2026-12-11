from __future__ import annotations

import hashlib
import importlib.util
import math
from pathlib import Path

import numpy as np
import pytest

from rftest.calibration import (
    CalibrationError,
    LossTable,
    PathCalibration,
    format_calibration,
    load_calibration,
    parse_calibration,
)
from rftest.sim.instruments import SIM_INPUT_CABLE, SIM_OUTPUT_CABLE

ROOT = Path(__file__).resolve().parents[2]
SIM_CAL = ROOT / "cal" / "sim_cables.csv"

GOOD = """# comment lines are ignored
path,freq_hz,loss_db
input,1e9,1.0
input,2e9,2.0
output,1e9,0.5
output,3e9,1.5
"""


def test_interpolates_linearly_and_is_exact_at_points() -> None:
    cal = parse_calibration(GOOD)
    assert cal.input.loss_db(1e9) == 1.0
    assert cal.input.loss_db(2e9) == 2.0
    assert cal.input.loss_db(1.25e9) == pytest.approx(1.25)
    assert cal.output.loss_db(2e9) == pytest.approx(1.0)


@pytest.mark.parametrize("freq", [0.999e9, 2.001e9, 0.0])
def test_refuses_to_extrapolate(freq: float) -> None:
    with pytest.raises(CalibrationError, match="outside the calibrated range"):
        parse_calibration(GOOD).input.loss_db(freq)


def test_flat_table_applies_everywhere() -> None:
    cal = PathCalibration.flat(1.5, 2.5)
    assert cal.input.loss_db(9e3) == 1.5
    assert cal.output.loss_db(7.5e9) == 2.5
    assert PathCalibration.none().output.loss_db(1e9) == 0.0


def test_rows_may_be_in_any_order() -> None:
    shuffled = "path,freq_hz,loss_db\noutput,2e9,2\ninput,2e9,1\noutput,1e9,1\ninput,1e9,0.5\n"
    cal = parse_calibration(shuffled)
    assert cal.input.freqs_hz == (1e9, 2e9)
    assert cal.output.loss_db(1.5e9) == pytest.approx(1.5)


@pytest.mark.parametrize(
    ("text", "match"),
    [
        ("freq,loss\n1e9,1\n", "header"),
        ("path,freq_hz,loss_db\ninput,1e9,1\n", "no points for the output path"),
        ("path,freq_hz,loss_db\ninput,1e9,1\noutput,1e9,x\n", "data row 2"),
        ("path,freq_hz,loss_db\nmiddle,1e9,1\n", "path must be one of"),
        ("path,freq_hz,loss_db\ninput,1e9,-1\noutput,1e9,1\n", "outside 0 to"),
        ("path,freq_hz,loss_db\ninput,1e9,99\noutput,1e9,1\n", "outside 0 to"),
        ("path,freq_hz,loss_db\ninput,-1e9,1\noutput,1e9,1\n", "positive"),
        ("path,freq_hz,loss_db\ninput,nan,1\noutput,1e9,1\n", "positive"),
        ("path,freq_hz,loss_db\ninput,1e9,1\ninput,1e9,2\noutput,1e9,1\n", "duplicates"),
        ("path,freq_hz,loss_db\ninput,1e9\noutput,1e9,1\n", "3 columns"),
        ("path,freq_hz,loss_db\ninput,1e9,1,7\noutput,1e9,1\n", "3 columns"),
    ],
)
def test_invalid_files_are_rejected_with_a_reason(text: str, match: str) -> None:
    with pytest.raises(CalibrationError, match=match):
        parse_calibration(text)


def test_loss_table_needs_matching_increasing_points() -> None:
    with pytest.raises(CalibrationError):
        LossTable((), ())
    with pytest.raises(CalibrationError):
        LossTable((2.0, 1.0), (0.0, 0.0))
    with pytest.raises(CalibrationError):
        LossTable((1.0,), (0.0, 1.0))


def test_format_round_trips() -> None:
    points = {"input": [(1e9, 1.25), (2e9, 1.5)], "output": [(1e9, 2.0)]}
    cal = parse_calibration(format_calibration(points, "two\nlines"))
    assert cal.input.losses_db == (1.25, 1.5)
    assert cal.output.freqs_hz == (1e9,)


def test_load_records_source_and_hash(tmp_path: Path) -> None:
    path = tmp_path / "cal.csv"
    path.write_text(GOOD)
    cal = load_calibration(path)
    assert cal.source == str(path)
    assert cal.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()


def test_committed_sim_cal_matches_the_generator_script() -> None:
    spec = importlib.util.spec_from_file_location(
        "write_sim_cal", ROOT / "scripts/write_sim_cal.py"
    )
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert SIM_CAL.read_text(encoding="utf-8") == module.calibration_text()


def test_sim_cal_interpolation_error_is_negligible() -> None:
    """Linear interpolation between 50 MHz points against the true cable curve."""
    cal = load_calibration(SIM_CAL)
    freqs = np.linspace(50e6, 7.5e9, 5001)
    for table, cable in ((cal.input, SIM_INPUT_CABLE), (cal.output, SIM_OUTPUT_CABLE)):
        worst = max(abs(table.loss_db(f) - cable.loss_db(f)) for f in freqs)
        # sqrt(f) is most curved at the low end; 4 decimals in the file add <= 5e-5 dB.
        assert worst < 0.01, worst
        assert math.isfinite(worst)
