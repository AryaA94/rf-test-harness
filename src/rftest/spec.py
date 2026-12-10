"""Loading and validating the test specification (limits and test conditions).

A malformed spec file must stop the run before any DUT is tested: a typo
that silently dropped a limit would turn a test into an automatic pass.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

SUPPORTED_SCHEMA = 1
KNOWN_UNITS = {"dB", "dBm", "dBc", "Hz"}


class SpecError(ValueError):
    """The spec file is missing a field, has a wrong type, or is inconsistent."""


@dataclass(frozen=True)
class Limit:
    """Acceptance window for one measured value. Either side may be open."""

    name: str
    unit: str
    low: float | None = None
    high: float | None = None
    freq_hz: float | None = None

    __test__ = False  # not a pytest test class

    def margin(self, value: float) -> float:
        """Distance to the nearest limit: positive inside the window, negative outside."""
        sides = []
        if self.low is not None:
            sides.append(value - self.low)
        if self.high is not None:
            sides.append(self.high - value)
        return min(sides)

    def passes(self, value: float) -> bool:
        return self.margin(value) >= 0


@dataclass(frozen=True)
class Band:
    start_hz: float
    center_hz: float
    stop_hz: float


@dataclass(frozen=True)
class P1dbSweep:
    start_pin_dbm: float
    stop_pin_dbm: float
    coarse_step_db: float
    resolution_db: float


@dataclass(frozen=True)
class Conditions:
    small_signal_pin_dbm: float
    flatness_points: int
    harmonic_pin_dbm: float
    p1db: P1dbSweep


@dataclass(frozen=True)
class Spec:
    part_number: str
    band: Band
    conditions: Conditions
    limits: dict[str, Limit]  # single-valued tests, by name
    point_limits: dict[str, tuple[Limit, ...]]  # per-frequency tests, by name
    source: str  # file path, for traceability
    sha256: str  # hash of the file contents, stored with every run

    def limit(self, name: str) -> Limit:
        try:
            return self.limits[name]
        except KeyError:
            raise SpecError(f"spec has no limit named {name!r}") from None

    def flatness_frequencies(self) -> list[float]:
        n = self.conditions.flatness_points
        step = (self.band.stop_hz - self.band.start_hz) / (n - 1)
        return [self.band.start_hz + i * step for i in range(n)]


# --------------------------------------------------------------------------- parsing


def _get(node: Any, key: str, path: str) -> Any:
    if not isinstance(node, dict):
        raise SpecError(f"{path}: expected a mapping")
    if key not in node:
        raise SpecError(f"{path}.{key}: missing")
    return node[key]


def _number(node: Any, key: str, path: str) -> float:
    value = _get(node, key, path)
    # bool is a subclass of int in Python; "max: yes" must not become 1.0.
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise SpecError(f"{path}.{key}: expected a number, got {value!r}")
    return float(value)


def _optional_number(node: dict[str, Any], key: str, path: str) -> float | None:
    return _number(node, key, path) if key in node else None


def _limit(name: str, node: Any, path: str, freq_hz: float | None = None) -> Limit:
    unit = str(_get(node, "unit", path))
    allowed = {"unit", "min", "max", "freq_hz", "points"}
    unknown = set(node) - allowed
    if unknown:
        raise SpecError(f"{path}: unknown keys {sorted(unknown)} (typo?)")
    low = _optional_number(node, "min", path)
    high = _optional_number(node, "max", path)
    if low is None and high is None:
        raise SpecError(f"{path}: needs at least one of min / max")
    if low is not None and high is not None and low > high:
        raise SpecError(f"{path}: min {low} is greater than max {high}")
    return Limit(name, unit, low, high, freq_hz)


def parse_spec(data: Any, source: str = "<memory>", sha256: str = "") -> Spec:
    if not isinstance(data, dict):
        raise SpecError("spec: top level must be a mapping")
    schema = _get(data, "schema_version", "spec")
    if schema != SUPPORTED_SCHEMA:
        raise SpecError(f"spec.schema_version: {schema!r} not supported (expected 1)")

    band_node = _get(data, "band", "spec")
    band = Band(
        _number(band_node, "start_hz", "spec.band"),
        _number(band_node, "center_hz", "spec.band"),
        _number(band_node, "stop_hz", "spec.band"),
    )
    if not band.start_hz < band.center_hz < band.stop_hz:
        raise SpecError("spec.band: need start_hz < center_hz < stop_hz")

    cond = _get(data, "conditions", "spec")
    p1 = _get(cond, "p1db", "spec.conditions")
    path = "spec.conditions.p1db"
    p1db = P1dbSweep(
        _number(p1, "start_pin_dbm", path),
        _number(p1, "stop_pin_dbm", path),
        _number(p1, "coarse_step_db", path),
        _number(p1, "resolution_db", path),
    )
    if p1db.start_pin_dbm >= p1db.stop_pin_dbm:
        raise SpecError(f"{path}: start_pin_dbm must be below stop_pin_dbm")
    if not 0 < p1db.resolution_db < p1db.coarse_step_db:
        raise SpecError(f"{path}: need 0 < resolution_db < coarse_step_db")
    points = _number(cond, "flatness_points", "spec.conditions")
    if points != int(points) or points < 2:
        raise SpecError("spec.conditions.flatness_points: need an integer >= 2")
    conditions = Conditions(
        _number(cond, "small_signal_pin_dbm", "spec.conditions"),
        int(points),
        _number(cond, "harmonic_pin_dbm", "spec.conditions"),
        p1db,
    )

    limits: dict[str, Limit] = {}
    point_limits: dict[str, tuple[Limit, ...]] = {}
    limits_node = _get(data, "limits", "spec")
    if not isinstance(limits_node, dict) or not limits_node:
        raise SpecError("spec.limits: expected a non-empty mapping")
    for name, node in limits_node.items():
        path = f"spec.limits.{name}"
        if not isinstance(node, dict):
            raise SpecError(f"{path}: expected a mapping")
        unit = _get(node, "unit", path)
        if unit not in KNOWN_UNITS:
            raise SpecError(f"{path}.unit: {unit!r} not one of {sorted(KNOWN_UNITS)}")
        if "points" in node:
            entries = node["points"]
            if not isinstance(entries, list) or not entries:
                raise SpecError(f"{path}.points: expected a non-empty list")
            point_limits[name] = tuple(
                _limit(
                    name,
                    {**entry, "unit": unit},
                    f"{path}.points[{i}]",
                    _number(entry, "freq_hz", f"{path}.points[{i}]"),
                )
                for i, entry in enumerate(entries)
            )
        else:
            limits[name] = _limit(name, node, path)

    return Spec(
        part_number=str(_get(data, "part_number", "spec")),
        band=band,
        conditions=conditions,
        limits=limits,
        point_limits=point_limits,
        source=source,
        sha256=sha256,
    )


def load_spec(path: str | Path) -> Spec:
    raw = Path(path).read_bytes()
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise SpecError(f"{path}: not valid YAML: {exc}") from exc
    return parse_spec(data, str(path), hashlib.sha256(raw).hexdigest())
