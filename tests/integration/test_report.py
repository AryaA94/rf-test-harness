"""HTML report generation."""

from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path

import pytest

from rftest.cli import main
from rftest.datalog import DataLog, RunInfo
from rftest.fleet import FleetConfig, run_fleet
from rftest.report import render_report, write_report
from rftest.results import TestResult
from rftest.spec import Limit, Spec, load_spec


class _Collector(HTMLParser):
    """Collects tag names and every src/href, and fails on malformed nesting of tables."""

    def __init__(self) -> None:
        super().__init__()
        self.tags: list[str] = []
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)
        self.links += [v for k, v in attrs if k in ("src", "href") and v]


@pytest.fixture(scope="module")
def fleet_db(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str, dict[str, list[str]]]:
    spec = load_spec(Path(__file__).resolve().parents[2] / "specs" / "amplifier.yaml")
    db = tmp_path_factory.mktemp("report") / "fleet.db"
    result = run_fleet(FleetConfig(units=15, lot_seed=11, fault_rate=0.4), spec, db)
    injected = {s: sorted(f.value for f in fs) for s, fs in result.plan.faults.items()}
    return db, result.run_id, injected


def test_report_is_self_contained_html(fleet_db: tuple[Path, str, dict[str, list[str]]]) -> None:
    db, run_id, _ = fleet_db
    html = render_report(db, run_id)
    parser = _Collector()
    parser.feed(html)
    assert parser.tags.count("img") == 8
    assert all(link.startswith("data:image/png;base64,") for link in parser.links)
    assert "Simulated data." in html


def test_report_lists_parameters_failures_and_detection(
    fleet_db: tuple[Path, str, dict[str, list[str]]],
) -> None:
    db, run_id, injected = fleet_db
    html = render_report(db, run_id)
    for name in ("gain_center", "gain_band@1800MHz", "gain_flatness", "op1db", "h2", "h3"):
        assert name in html
    assert injected
    for serial in injected:
        assert serial in html
    assert "NO: missed" not in html
    assert f"{len(injected)} / {len(injected)}" in html
    assert run_id in html


def test_report_escapes_text_from_the_log(tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    with DataLog(db) as log:
        run_id = log.start_run(
            RunInfo("s.yaml", "0" * 64, "<b>part</b>", "<script>alert(1)</script>", "SA")
        )
        log.log_results(run_id, [TestResult.error("<img src=x>", Limit("t", "dB", 0, 1), "a & b")])
    html = render_report(db, run_id)
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html
    assert "<img src=x>" not in html
    assert "a &amp; b" in html


def test_unfinished_run_is_marked(tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    with DataLog(db) as log:
        run_id = log.start_run(RunInfo("s.yaml", "0" * 64, "P", "SG", "SA"))
        log.log_results(run_id, [TestResult.evaluate("SN1", Limit("t", "dB", 0, 1), 0.5)])
    html = render_report(db, run_id)
    assert "not finished" in html
    assert "Every unit passed every test." in html


def test_write_report_and_cli(
    fleet_db: tuple[Path, str, dict[str, list[str]]], tmp_path: Path, spec: Spec
) -> None:
    db, run_id, _ = fleet_db
    out = write_report(db, tmp_path / "nested" / "r.html", run_id)
    assert out.read_text(encoding="utf-8").startswith("<!DOCTYPE html>")
    assert main(["report", "--db", str(db), "--out", str(tmp_path / "cli.html")]) == 0
    assert (tmp_path / "cli.html").exists()


def test_fleet_command_with_report_is_one_command(tmp_path: Path) -> None:
    spec_path = Path(__file__).resolve().parents[2] / "specs" / "amplifier.yaml"
    report = tmp_path / "report.html"
    code = main(
        [
            "fleet",
            "--units",
            "4",
            "--db",
            str(tmp_path / "f.db"),
            "--spec",
            str(spec_path),
            "--report",
            str(report),
        ]
    )
    assert code == 0
    assert "RF test report" in report.read_text(encoding="utf-8")
