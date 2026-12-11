"""SQLite data log."""

from __future__ import annotations

import sqlite3
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from rftest.datalog import (
    SCHEMA,
    SCHEMA_VERSION,
    DataLog,
    DataLogError,
    RunInfo,
    git_revision,
    open_readonly,
)
from rftest.results import Status, TestResult
from rftest.spec import Limit

LIMIT = Limit("gain_center", "dB", 19.0, 21.0)
BAND = Limit("gain_band", "dB", 18.5, 21.5, 1.8e9)


def _info() -> RunInfo:
    return RunInfo(
        spec_path="specs/amplifier.yaml",
        spec_sha256="ab" * 32,
        part_number="SIM-AMP-2G0",
        generator_idn="SimRF,SG-6000,SG1,1.2.0",
        analyzer_idn="SimRF,SA-7000,SA1,2.4.1",
        lot_seed=3,
    )


def _results() -> list[TestResult]:
    return [
        TestResult.evaluate("SN1", LIMIT, 20.1),
        TestResult.evaluate("SN1", BAND, 18.0),
        TestResult.error("SN1", Limit("op1db", "dBm", 14.5), "MeasurementError: not reached"),
    ]


def test_round_trip(tmp_path: Path) -> None:
    written = _results()
    with DataLog(tmp_path / "log.db") as log:
        run_id = log.start_run(_info())
        assert log.log_results(run_id, written) == 3
        log.finish_run(run_id)
        assert log.results(run_id) == written  # every field, including timestamps
        assert log.latest_run_id() == run_id
        run = log.run(run_id)
        assert run["generator_idn"] == "SimRF,SG-6000,SG1,1.2.0"
        assert run["finished_at"] is not None


def test_view_carries_run_metadata_onto_each_row(tmp_path: Path) -> None:
    with DataLog(tmp_path / "log.db") as log:
        run_id = log.start_run(_info())
        log.log_results(run_id, _results())
        rows = log.conn.execute("SELECT * FROM v_results ORDER BY timestamp").fetchall()
        assert len(rows) == 3
        assert {row["analyzer_idn"] for row in rows} == {"SimRF,SA-7000,SA1,2.4.1"}
        assert all(
            len(row["git_commit"]) in (40, 7) or row["git_commit"] == "unknown" for row in rows
        )


def test_batch_is_atomic(tmp_path: Path) -> None:
    good = TestResult.evaluate("SN1", LIMIT, 20.0)
    bad = TestResult(  # a PASS without a value violates a CHECK constraint
        "SN1", "x", Status.PASS, "dB", None, 0.0, 1.0, None
    )
    with DataLog(tmp_path / "log.db") as log:
        run_id = log.start_run(_info())
        with pytest.raises(sqlite3.IntegrityError):
            log.log_results(run_id, [good, bad])
        assert log.results(run_id) == []  # the good row was rolled back too


@pytest.mark.parametrize(
    ("status", "value", "margin"),
    [
        ("PASS", 20.0, -0.5),  # pass with negative margin
        ("FAIL", 20.0, 0.5),  # fail with positive margin
        ("MAYBE", 20.0, 0.5),  # unknown status
        ("FAIL", None, None),  # fail without a value
    ],
)
def test_check_constraints(
    tmp_path: Path, status: str, value: float | None, margin: float | None
) -> None:
    with DataLog(tmp_path / "log.db") as log:
        run_id = log.start_run(_info())
        with pytest.raises(sqlite3.IntegrityError):
            log.conn.execute(
                "INSERT INTO results (run_id, dut_serial, test_name, value, unit, low_limit,"
                " margin, status, timestamp) VALUES (?, 'SN1', 't', ?, 'dB', 0, ?, ?, 'now')",
                (run_id, value, margin, status),
            )


def test_results_need_an_existing_run(tmp_path: Path) -> None:
    with DataLog(tmp_path / "log.db") as log, pytest.raises(sqlite3.IntegrityError):
        log.log_results("no-such-run", _results())


def test_reopen_keeps_data_and_schema_version(tmp_path: Path) -> None:
    path = tmp_path / "log.db"
    with DataLog(path) as log:
        run_id = log.start_run(_info())
        log.log_results(run_id, _results())
    with DataLog(path) as log:
        assert len(log.results(run_id)) == 3
        assert log.conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION


def test_newer_schema_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "log.db"
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA user_version = 99")
    conn.close()
    with pytest.raises(DataLogError, match="schema version 99"):
        DataLog(path)


def test_errors_for_unknown_runs(tmp_path: Path) -> None:
    with DataLog(tmp_path / "log.db") as log:
        with pytest.raises(DataLogError):
            log.latest_run_id()
        with pytest.raises(DataLogError):
            log.finish_run("nope")
        with pytest.raises(DataLogError):
            log.run("nope")


def test_readonly_connection_cannot_write(tmp_path: Path) -> None:
    path = tmp_path / "log.db"
    DataLog(path).close()
    with open_readonly(path) as conn, pytest.raises(sqlite3.OperationalError):
        conn.execute("DELETE FROM runs")
    with pytest.raises(DataLogError):
        open_readonly(tmp_path / "missing.db")


def test_git_revision_inside_and_outside_a_repo(tmp_path: Path) -> None:
    outside = tmp_path / "not-a-repo"
    outside.mkdir()
    assert git_revision(outside) == ("unknown", True)

    repo = tmp_path / "repo"
    repo.mkdir()
    env = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "f.txt").write_text("a")
    subprocess.run(["git", "-C", str(repo), "add", "f.txt"], check=True)
    subprocess.run(["git", "-C", str(repo), *env, "commit", "-qm", "init"], check=True)
    commit, dirty = git_revision(repo)
    assert len(commit) == 40
    assert dirty is False
    (repo / "f.txt").write_text("b")
    assert git_revision(repo) == (commit, True)


def _v1_schema() -> str:
    """The version-1 schema: today's, without the calibration columns."""
    columns = (
        ",\n    cal_path        TEXT NOT NULL DEFAULT '',"
        "\n    cal_sha256      TEXT NOT NULL DEFAULT ''"
    )
    v1 = SCHEMA.replace(columns, "").replace(",\n       u.cal_sha256", "")
    assert "cal_" not in v1
    return v1


def test_version_1_database_is_upgraded_in_place(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(_v1_schema() + "PRAGMA user_version = 1;")
    conn.execute(
        """INSERT INTO runs (run_id, started_at, git_commit, git_dirty, harness_version,
               spec_path, spec_sha256, part_number, generator_idn, analyzer_idn, host,
               python_version)
           VALUES ('old', 't', 'c', 0, 'v', 's', 'h', 'p', 'g', 'a', 'x', 'y')"""
    )
    conn.commit()
    conn.close()
    with DataLog(path) as log:
        assert log.conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert log.run("old")["cal_path"] == ""
        new = log.start_run(replace(_info(), run_id="new", cal_path="c.csv", cal_sha256="f"))
        log.log_results(new, _results())
        rows = log.conn.execute(
            "SELECT DISTINCT cal_sha256 FROM v_results WHERE run_id = 'new'"
        ).fetchall()
        assert [r[0] for r in rows] == ["f"]
