"""Command-line entry point: ``rftest fleet``, ``rftest stats`` and ``rftest report``."""

from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

from rftest.datalog import DataLog, open_readonly
from rftest.fleet import FleetConfig, FleetPlan, run_fleet
from rftest.plots import save_histograms
from rftest.report import write_report
from rftest.spec import load_spec
from rftest.stats import dut_summaries, format_table, overall_yield, parameter_stats

DEFAULT_SPEC = "specs/amplifier.yaml"


def _cmd_fleet(args: argparse.Namespace) -> int:
    spec = load_spec(args.spec)
    config = FleetConfig(
        units=args.units,
        lot_seed=args.lot_seed,
        fault_rate=args.fault_rate,
        time_scale=args.time_scale,
    )

    def progress(done: int, total: int, serial: str) -> None:
        if done % max(1, total // 10) == 0 or done == total:
            print(f"  tested {done}/{total} ({serial})", file=sys.stderr)

    print(
        f"Simulated fleet: {config.units} units, lot seed {config.lot_seed}, "
        f"fault rate {config.fault_rate:.0%}",
        file=sys.stderr,
    )
    start = time.perf_counter()
    result = run_fleet(config, spec, args.db, progress=progress)
    elapsed = time.perf_counter() - start
    print(f"Run {result.run_id} logged to {args.db} in {elapsed:.1f} s\n")
    status = _print_stats(args.db, result.run_id, args.plots)
    if args.report:
        path = write_report(args.db, args.report, result.run_id)
        print(f"Report written to {path}")
    return status


def _cmd_stats(args: argparse.Namespace) -> int:
    with DataLog(args.db) as log:
        run_id = args.run or log.latest_run_id()
    return _print_stats(args.db, run_id, args.plots)


def _cmd_report(args: argparse.Namespace) -> int:
    path = write_report(args.db, args.out, args.run)
    print(f"Report written to {path}")
    return 0


def _print_stats(db: str, run_id: str, plots: str | None) -> int:
    with DataLog(db) as log:
        results = log.results(run_id)
    with open_readonly(db) as conn:
        notes = conn.execute("SELECT notes FROM runs WHERE run_id = ?", (run_id,)).fetchone()[0]
    params = parameter_stats(results)
    duts = dut_summaries(results)
    print(format_table(params))
    failing = [d for d in duts if not d.passed]
    print(
        f"\nUnits: {len(duts)}, passed all tests: {len(duts) - len(failing)}, "
        f"overall yield {overall_yield(duts):.1%}"
    )
    injected = FleetPlan.injected_from_notes(notes)
    if injected:
        caught = sum(1 for d in failing if d.serial in injected)
        print(f"Injected faults (simulation): {len(injected)}, caught: {caught}")
    for d in failing:
        why = ", ".join(
            [*(f"{t} FAIL" for t in d.failed_tests), *(f"{t} ERROR" for t in d.error_tests)]
        )
        tag = f" [injected: {', '.join(injected[d.serial])}]" if d.serial in injected else ""
        print(f"  {d.serial}: {why}{tag}")
    if plots:
        paths = save_histograms(params, plots)
        print(f"\n{len(paths)} histograms written to {plots}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="rftest", description=__doc__)
    parser.add_argument(
        "-v", "--verbose", action="count", default=0, help="more logging (-vv for I/O)"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    fleet = sub.add_parser("fleet", help="test a simulated lot and print statistics")
    fleet.add_argument("--units", type=int, default=200)
    fleet.add_argument("--lot-seed", type=int, default=1)
    fleet.add_argument("--fault-rate", type=float, default=0.05)
    fleet.add_argument(
        "--time-scale",
        type=float,
        default=0.0,
        help="simulated instrument delays (1 = nominal, 0 = none)",
    )
    fleet.add_argument("--spec", default=DEFAULT_SPEC)
    fleet.add_argument("--db", default="out/fleet.db")
    fleet.add_argument("--plots", default=None, help="directory for histogram PNGs")
    fleet.add_argument("--report", default=None, help="also write the HTML report to this file")
    fleet.set_defaults(func=_cmd_fleet)

    stats = sub.add_parser("stats", help="statistics for a logged run")
    stats.add_argument("--db", default="out/fleet.db")
    stats.add_argument("--run", default=None, help="run id (default: latest)")
    stats.add_argument("--plots", default=None, help="directory for histogram PNGs")
    stats.set_defaults(func=_cmd_stats)

    report = sub.add_parser("report", help="write the HTML report for a logged run")
    report.add_argument("--db", default="out/fleet.db")
    report.add_argument("--run", default=None, help="run id (default: latest)")
    report.add_argument("--out", default="out/report.html")
    report.set_defaults(func=_cmd_report)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    level = {0: logging.WARNING, 1: logging.INFO}.get(args.verbose, logging.DEBUG)
    logging.basicConfig(level=level, format="%(levelname)s %(name)s: %(message)s")
    Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    result: int = args.func(args)
    return result


if __name__ == "__main__":
    sys.exit(main())
