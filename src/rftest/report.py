"""Self-contained HTML report for one logged run (fleet or single DUT).

The output is a single file: styles are inline and the histograms are
embedded as base64 PNGs, so the report opens offline and can be attached to
an email or archived next to the database.
"""

from __future__ import annotations

import base64
from collections import defaultdict
from pathlib import Path
from typing import Any

from jinja2 import Environment, PackageLoader, StrictUndefined, select_autoescape

from rftest import __version__
from rftest.datalog import DataLog
from rftest.fleet import FleetPlan
from rftest.plots import histogram_png
from rftest.results import TestResult
from rftest.stats import dut_summaries, overall_yield, parameter_stats


def _num(value: float | None, digits: int = 3) -> str:
    return "-" if value is None else f"{value:.{digits}f}"


def _environment() -> Environment:
    env = Environment(
        loader=PackageLoader("rftest", "templates"),
        autoescape=select_autoescape(["html", "j2"], default_for_string=True),
        undefined=StrictUndefined,  # a typo in the template fails instead of rendering blank
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["num"] = _num
    return env


def report_context(db_path: str | Path, run_id: str | None = None) -> dict[str, Any]:
    """Everything the template needs, computed from the data log."""
    with DataLog(db_path) as log:
        run_id = run_id or log.latest_run_id()
        run = dict(log.run(run_id))
        results = log.results(run_id)

    params = parameter_stats(results)
    duts = dut_summaries(results)
    failing = [d for d in duts if not d.passed]
    failing_serials = {d.serial for d in failing}
    injected = FleetPlan.injected_from_notes(run["notes"])
    clean = [r for r in results if r.dut_serial not in injected]

    per_dut: dict[str, list[TestResult]] = defaultdict(list)
    for r in results:
        per_dut[r.dut_serial].append(r)

    plots = [
        {
            "png": base64.b64encode(histogram_png(p)).decode("ascii"),
            "alt": f"Histogram of {p.key.label} in {p.unit}: n={p.n_measured}, "
            f"mean {_num(p.mean)}, limits {_num(p.low, 2)} to {_num(p.high, 2)}",
        }
        for p in params
        if p.n_measured
    ]
    return {
        "run": run,
        "params": params,
        "clean_params": parameter_stats(clean) if injected else [],
        "duts": duts,
        "failing": failing,
        "failing_serials": failing_serials,
        "passed_count": len(duts) - len(failing),
        "overall_yield": overall_yield(duts),
        "result_count": len(results),
        "injected": injected,
        "caught_count": sum(1 for s in injected if s in failing_serials),
        "per_dut": sorted(per_dut.items()),
        "plots": plots,
        "version": __version__,
        "db_name": Path(db_path).name,
    }


def render_report(db_path: str | Path, run_id: str | None = None) -> str:
    template = _environment().get_template("report.html.j2")
    return template.render(**report_context(db_path, run_id))


def write_report(db_path: str | Path, out_path: str | Path, run_id: str | None = None) -> Path:
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_report(db_path, run_id), encoding="utf-8")
    return out
