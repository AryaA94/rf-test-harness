"""The amplifier test plan: which measurements run, and how they map to limits.

Each :class:`Step` makes one or more measurements and returns values for a
fixed, known-in-advance set of limits. :func:`run_step` turns them into
:class:`~rftest.results.TestResult` records. Its guarantees:

* every limit the step declares gets exactly one result, so a test can never
  disappear from the report;
* an instrument or measurement problem gives ERROR for all of the step's
  limits, never PASS;
* anything else (a bug in the harness) is not caught and stops the run.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

from rftest.drivers import InstrumentError
from rftest.measurements import (
    MeasurementError,
    Station,
    flatness_db,
    gain_sweep,
    measure_gain,
    measure_harmonics,
    measure_p1db,
)
from rftest.results import Status, TestResult
from rftest.spec import Limit, Spec

log = logging.getLogger(__name__)

Measured = list[tuple[Limit, float, str]]  # (limit, value, note)


@dataclass(frozen=True)
class Step:
    name: str
    limits: Callable[[Spec], list[Limit]]
    run: Callable[[Station, Spec], Measured]


# --------------------------------------------------------------------------- steps


def _gain_center(station: Station, spec: Spec) -> Measured:
    point = measure_gain(station, spec.band.center_hz, spec.conditions.small_signal_pin_dbm)
    return [(spec.limit("gain_center"), point.gain_db, "")]


def _gain_sweep_limits(spec: Spec) -> list[Limit]:
    return [*spec.point_limits.get("gain_band", ()), spec.limit("gain_flatness")]


def _gain_sweep(station: Station, spec: Spec) -> Measured:
    sweep_freqs = spec.flatness_frequencies()
    band_limits = spec.point_limits.get("gain_band", ())
    extra = [lim.freq_hz for lim in band_limits if lim.freq_hz not in sweep_freqs]
    freqs = sorted({*sweep_freqs, *(f for f in extra if f is not None)})
    points = {
        p.freq_hz: p for p in gain_sweep(station, freqs, spec.conditions.small_signal_pin_dbm)
    }
    out: Measured = [(lim, points[lim.freq_hz].gain_db, "") for lim in band_limits if lim.freq_hz]
    flatness = flatness_db([points[f] for f in sweep_freqs])
    out.append((spec.limit("gain_flatness"), flatness, f"{len(sweep_freqs)} points"))
    return out


def _p1db(station: Station, spec: Spec) -> Measured:
    sweep = spec.conditions.p1db
    result = measure_p1db(
        station,
        spec.band.center_hz,
        sweep.start_pin_dbm,
        sweep.stop_pin_dbm,
        sweep.coarse_step_db,
        sweep.resolution_db,
    )
    note = f"IP1dB {result.ip1db_dbm:.2f} dBm, {len(result.points)} points"
    return [(spec.limit("op1db"), result.op1db_dbm, note)]


def _harmonics(station: Station, spec: Spec) -> Measured:
    _, harmonics = measure_harmonics(
        station, spec.band.center_hz, spec.conditions.harmonic_pin_dbm, (2, 3)
    )
    out: Measured = []
    for h in harmonics:
        note = "below noise floor; value is an upper bound" if h.below_floor else ""
        out.append((spec.limit(f"h{h.order}"), h.level_dbc, note))
    return out


STEPS: tuple[Step, ...] = (
    Step("gain_center", lambda s: [s.limit("gain_center")], _gain_center),
    Step("gain_sweep", _gain_sweep_limits, _gain_sweep),
    Step("p1db", lambda s: [s.limit("op1db")], _p1db),
    Step("harmonics", lambda s: [s.limit("h2"), s.limit("h3")], _harmonics),
)
STEP_BY_NAME = {step.name: step for step in STEPS}


# --------------------------------------------------------------------------- running


def run_step(step: Step, station: Station, spec: Spec, serial: str) -> list[TestResult]:
    limits = step.limits(spec)
    try:
        measured = step.run(station, spec)
    except (InstrumentError, MeasurementError) as exc:
        log.warning("%s %s: %s: %s", serial, step.name, type(exc).__name__, exc)
        station.forget_settings()
        message = f"{type(exc).__name__}: {exc}"
        return [TestResult.error(serial, limit, message) for limit in limits]

    by_key = {(lim.name, lim.freq_hz): (value, note) for lim, value, note in measured}
    results = []
    for limit in limits:
        key = (limit.name, limit.freq_hz)
        if key not in by_key:
            results.append(TestResult.error(serial, limit, "step produced no value"))
            continue
        value, note = by_key[key]
        results.append(TestResult.evaluate(serial, limit, value, note))
    return results


def run_dut(
    station: Station, spec: Spec, serial: str, steps: tuple[Step, ...] = STEPS
) -> list[TestResult]:
    """Run every step on one DUT. The RF output is off when this returns."""
    results: list[TestResult] = []
    with station.rf_safe():
        for step in steps:
            results.extend(run_step(step, station, spec, serial))
    failed = sum(r.status is not Status.PASS for r in results)
    log.info("%s: %d results, %d not passing", serial, len(results), failed)
    return results


def dut_passed(results: list[TestResult]) -> bool:
    return bool(results) and all(r.status is Status.PASS for r in results)
