"""Path-loss calibration: cable and fixture loss versus frequency.

The generator sets power at its own connector and the analyzer reads power at
its own input. The DUT sits between them behind cables whose loss grows with
frequency, so a reading is only meaningful at the DUT's reference plane after
those losses are added back. A calibration file holds measured loss points for
each path; between points the loss is interpolated linearly in frequency.

File format (CSV, one header row, ``#`` starts a comment line)::

    path,freq_hz,loss_db
    input,1.0e9,1.10
    output,1.0e9,1.32
    ...

``path`` is ``input`` (generator to DUT input) or ``output`` (DUT output to
analyzer). Frequencies outside a path's calibrated range raise
:class:`CalibrationError` instead of extrapolating: a correction that was never
measured is not applied silently.
"""

from __future__ import annotations

import bisect
import csv
import hashlib
import io
import math
from dataclasses import dataclass
from pathlib import Path

PATHS = ("input", "output")
MAX_LOSS_DB = 60.0  # a larger "loss" is a typo or a sign error, not a cable


class CalibrationError(ValueError):
    """The calibration file is invalid or does not cover the requested frequency."""


@dataclass(frozen=True)
class LossTable:
    """Loss in dB at increasing frequencies, linearly interpolated between points."""

    freqs_hz: tuple[float, ...]
    losses_db: tuple[float, ...]

    def __post_init__(self) -> None:
        if len(self.freqs_hz) != len(self.losses_db):
            raise CalibrationError("frequency and loss lists differ in length")
        if not self.freqs_hz:
            raise CalibrationError("a loss table needs at least one point")
        if any(b <= a for a, b in zip(self.freqs_hz, self.freqs_hz[1:], strict=False)):
            raise CalibrationError("frequencies must be strictly increasing (no duplicates)")

    @classmethod
    def flat(cls, loss_db: float) -> LossTable:
        """The same loss at every frequency (e.g. no cables: 0 dB)."""
        return cls((0.0, math.inf), (loss_db, loss_db))

    @property
    def is_flat(self) -> bool:
        return self.freqs_hz == (0.0, math.inf)

    def loss_db(self, freq_hz: float) -> float:
        low, high = self.freqs_hz[0], self.freqs_hz[-1]
        if not low <= freq_hz <= high:
            raise CalibrationError(
                f"{freq_hz / 1e6:.3f} MHz is outside the calibrated range "
                f"{low / 1e6:.3f} to {high / 1e6:.3f} MHz"
            )
        if self.is_flat:
            return self.losses_db[0]
        i = bisect.bisect_left(self.freqs_hz, freq_hz)
        if self.freqs_hz[i] == freq_hz:
            return self.losses_db[i]
        f0, f1 = self.freqs_hz[i - 1], self.freqs_hz[i]
        l0, l1 = self.losses_db[i - 1], self.losses_db[i]
        return l0 + (l1 - l0) * (freq_hz - f0) / (f1 - f0)


@dataclass(frozen=True)
class PathCalibration:
    input: LossTable
    output: LossTable
    source: str = ""
    sha256: str = ""

    @classmethod
    def none(cls) -> PathCalibration:
        """No correction: 0 dB on both paths at all frequencies."""
        return cls(LossTable.flat(0.0), LossTable.flat(0.0))

    @classmethod
    def flat(cls, input_loss_db: float, output_loss_db: float) -> PathCalibration:
        return cls(LossTable.flat(input_loss_db), LossTable.flat(output_loss_db))


def parse_calibration(text: str, source: str = "<string>") -> PathCalibration:
    """Parse calibration CSV text. Every problem is reported with its line number."""
    lines = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    reader = csv.DictReader(io.StringIO("\n".join(lines)))
    if reader.fieldnames is None or [f.strip() for f in reader.fieldnames] != [
        "path",
        "freq_hz",
        "loss_db",
    ]:
        raise CalibrationError(f"{source}: header must be 'path,freq_hz,loss_db'")
    points: dict[str, list[tuple[float, float]]] = {p: [] for p in PATHS}
    for row_number, row in enumerate(reader, start=2):
        where = f"{source}: data row {row_number - 1}"
        if None in row or any(v is None for v in row.values()):
            raise CalibrationError(f"{where}: expected 3 columns")
        path = row["path"].strip()
        if path not in points:
            raise CalibrationError(f"{where}: path must be one of {PATHS}, not {path!r}")
        try:
            freq = float(row["freq_hz"])
            loss = float(row["loss_db"])
        except ValueError as exc:
            raise CalibrationError(f"{where}: {exc}") from None
        if not (math.isfinite(freq) and freq > 0):
            raise CalibrationError(f"{where}: frequency must be a positive number")
        if not (math.isfinite(loss) and 0.0 <= loss <= MAX_LOSS_DB):
            raise CalibrationError(f"{where}: loss {loss} dB is outside 0 to {MAX_LOSS_DB} dB")
        points[path].append((freq, loss))
    tables = {}
    for path, pts in points.items():
        if not pts:
            raise CalibrationError(f"{source}: no points for the {path} path")
        pts.sort()
        try:
            tables[path] = LossTable(tuple(f for f, _ in pts), tuple(loss for _, loss in pts))
        except CalibrationError as exc:
            raise CalibrationError(f"{source}: {path} path: {exc}") from None
    return PathCalibration(tables["input"], tables["output"], source=source)


def load_calibration(path: str | Path) -> PathCalibration:
    raw = Path(path).read_bytes()
    cal = parse_calibration(raw.decode("utf-8"), source=str(path))
    return PathCalibration(cal.input, cal.output, cal.source, hashlib.sha256(raw).hexdigest())


def format_calibration(points: dict[str, list[tuple[float, float]]], comment: str = "") -> str:
    """CSV text for the given points, in the format :func:`parse_calibration` reads."""
    out = io.StringIO()
    for line in comment.splitlines():
        out.write(f"# {line}\n")
    out.write("path,freq_hz,loss_db\n")
    for path in PATHS:
        for freq, loss in points.get(path, []):
            out.write(f"{path},{freq:.6e},{loss:.4f}\n")
    return out.getvalue()
