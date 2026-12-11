"""SQLite data log: one row per run, one row per test result.

Design choices:

* Run-level facts (git commit, instrument IDNs, spec hash) are stored once in
  ``runs``; ``v_results`` joins them back onto every result row.
* CHECK constraints enforce the same rules as the Python code, e.g. a PASS or
  FAIL row must have a value and a margin. A buggy writer cannot store a
  pass without a number.
* All results for one DUT are written in a single transaction, so a crash
  never leaves a half-tested unit in the log.
* Only parameterised queries are used.
"""

from __future__ import annotations

import platform
import sqlite3
import subprocess
import sys
import uuid
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from rftest import __version__
from rftest.results import Status, TestResult

SCHEMA_VERSION = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id          TEXT PRIMARY KEY,
    started_at      TEXT NOT NULL,
    finished_at     TEXT,
    git_commit      TEXT NOT NULL,
    git_dirty       INTEGER NOT NULL CHECK (git_dirty IN (0, 1)),
    harness_version TEXT NOT NULL,
    spec_path       TEXT NOT NULL,
    spec_sha256     TEXT NOT NULL,
    part_number     TEXT NOT NULL,
    generator_idn   TEXT NOT NULL,
    analyzer_idn    TEXT NOT NULL,
    lot_seed        INTEGER,
    host            TEXT NOT NULL,
    python_version  TEXT NOT NULL,
    notes           TEXT NOT NULL DEFAULT '',
    cal_path        TEXT NOT NULL DEFAULT '',
    cal_sha256      TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS results (
    id          INTEGER PRIMARY KEY,
    run_id      TEXT NOT NULL REFERENCES runs (run_id) ON DELETE CASCADE,
    dut_serial  TEXT NOT NULL,
    test_name   TEXT NOT NULL,
    freq_hz     REAL,
    value       REAL,
    unit        TEXT NOT NULL,
    low_limit   REAL,
    high_limit  REAL,
    margin      REAL,
    status      TEXT NOT NULL CHECK (status IN ('PASS', 'FAIL', 'ERROR')),
    message     TEXT NOT NULL DEFAULT '',
    timestamp   TEXT NOT NULL,
    CHECK (status = 'ERROR' OR (value IS NOT NULL AND margin IS NOT NULL)),
    CHECK (status != 'PASS' OR margin >= 0),
    CHECK (status != 'FAIL' OR margin < 0),
    CHECK (low_limit IS NOT NULL OR high_limit IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS idx_results_run_dut ON results (run_id, dut_serial);
CREATE INDEX IF NOT EXISTS idx_results_test ON results (test_name, freq_hz);

CREATE VIEW IF NOT EXISTS v_results AS
SELECT r.run_id, r.dut_serial, r.test_name, r.freq_hz, r.value, r.unit,
       r.low_limit, r.high_limit, r.margin, r.status, r.message, r.timestamp,
       u.generator_idn, u.analyzer_idn, u.git_commit, u.git_dirty, u.spec_sha256,
       u.cal_sha256
FROM results AS r JOIN runs AS u USING (run_id);
"""

# Upgrade scripts: MIGRATIONS[n] takes a version-n database to version n + 1.
MIGRATIONS = {
    1: """
ALTER TABLE runs ADD COLUMN cal_path TEXT NOT NULL DEFAULT '';
ALTER TABLE runs ADD COLUMN cal_sha256 TEXT NOT NULL DEFAULT '';
DROP VIEW v_results;
""",
}


class DataLogError(RuntimeError):
    pass


def git_revision(cwd: Path | None = None) -> tuple[str, bool]:
    """Current commit hash and whether the working tree has uncommitted changes.

    Returns ``("unknown", True)`` outside a git checkout (e.g. an installed
    wheel): the run is then marked as not reproducible from source control.
    """
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=cwd, capture_output=True, text=True, check=True
        ).stdout.strip()
        status = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return "unknown", True
    return commit, bool(status.strip())


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


@dataclass(frozen=True)
class RunInfo:
    spec_path: str
    spec_sha256: str
    part_number: str
    generator_idn: str
    analyzer_idn: str
    lot_seed: int | None = None
    notes: str = ""
    cal_path: str = ""
    cal_sha256: str = ""
    run_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    started_at: str = field(default_factory=_now)


class DataLog:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # isolation_level=None: autocommit, transactions are opened explicitly.
        self.conn = sqlite3.connect(self.path, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        try:
            self.conn.execute("PRAGMA foreign_keys = ON")
            self._migrate()
        except BaseException:
            self.conn.close()
            raise

    def _migrate(self) -> None:
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        if version == SCHEMA_VERSION:
            return
        if version > SCHEMA_VERSION or (version != 0 and version not in MIGRATIONS):
            raise DataLogError(
                f"{self.path}: schema version {version}, this harness writes {SCHEMA_VERSION}"
            )
        # A new database gets the full schema; an older one runs each upgrade
        # in turn, then the (idempotent) schema to recreate views and indexes.
        upgrades = "".join(MIGRATIONS[v] for v in range(version, SCHEMA_VERSION)) if version else ""
        # executescript() commits any open transaction first, so the
        # transaction is part of the script: all of the upgrade or none of it.
        self.conn.executescript(
            f"BEGIN;\n{upgrades}\n{SCHEMA}\nPRAGMA user_version = {SCHEMA_VERSION};\nCOMMIT;"
        )

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        self.conn.execute("BEGIN")
        try:
            yield self.conn
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        self.conn.execute("COMMIT")

    # -- writing --------------------------------------------------------------------

    def start_run(self, info: RunInfo, git_cwd: Path | None = None) -> str:
        commit, dirty = git_revision(git_cwd)
        with self.transaction() as conn:
            conn.execute(
                """INSERT INTO runs (run_id, started_at, git_commit, git_dirty, harness_version,
                       spec_path, spec_sha256, part_number, generator_idn, analyzer_idn,
                       lot_seed, host, python_version, notes, cal_path, cal_sha256)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    info.run_id,
                    info.started_at,
                    commit,
                    int(dirty),
                    __version__,
                    info.spec_path,
                    info.spec_sha256,
                    info.part_number,
                    info.generator_idn,
                    info.analyzer_idn,
                    info.lot_seed,
                    f"{platform.system()} {platform.release()} ({platform.machine()})",
                    sys.version.split()[0],
                    info.notes,
                    info.cal_path,
                    info.cal_sha256,
                ),
            )
        return info.run_id

    def log_results(self, run_id: str, results: Iterable[TestResult]) -> int:
        """Write results atomically. Returns the number of rows written."""
        rows = [
            (
                run_id,
                r.dut_serial,
                r.test_name,
                r.freq_hz,
                r.value,
                r.unit,
                r.low,
                r.high,
                r.margin,
                str(r.status),
                r.message,
                r.timestamp,
            )
            for r in results
        ]
        with self.transaction() as conn:
            conn.executemany(
                """INSERT INTO results (run_id, dut_serial, test_name, freq_hz, value, unit,
                       low_limit, high_limit, margin, status, message, timestamp)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                rows,
            )
        return len(rows)

    def finish_run(self, run_id: str) -> None:
        with self.transaction() as conn:
            updated = conn.execute(
                "UPDATE runs SET finished_at = ? WHERE run_id = ?", (_now(), run_id)
            ).rowcount
        if updated != 1:
            raise DataLogError(f"no run {run_id!r}")

    # -- reading --------------------------------------------------------------------

    def run(self, run_id: str) -> sqlite3.Row:
        row = self.conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            raise DataLogError(f"no run {run_id!r}")
        return row  # type: ignore[no-any-return]

    def latest_run_id(self) -> str:
        row = self.conn.execute(
            "SELECT run_id FROM runs ORDER BY started_at DESC, rowid DESC LIMIT 1"
        ).fetchone()
        if row is None:
            raise DataLogError(f"{self.path}: no runs logged")
        return str(row["run_id"])

    def results(self, run_id: str) -> list[TestResult]:
        rows = self.conn.execute(
            "SELECT * FROM results WHERE run_id = ? ORDER BY id", (run_id,)
        ).fetchall()
        return [
            TestResult(
                dut_serial=row["dut_serial"],
                test_name=row["test_name"],
                status=Status(row["status"]),
                unit=row["unit"],
                value=row["value"],
                low=row["low_limit"],
                high=row["high_limit"],
                margin=row["margin"],
                freq_hz=row["freq_hz"],
                message=row["message"],
                timestamp=row["timestamp"],
            )
            for row in rows
        ]

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> DataLog:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def open_readonly(path: str | Path) -> closing[sqlite3.Connection]:
    """Open an existing log for analysis without any chance of modifying it."""
    if not Path(path).exists():
        raise DataLogError(f"{path}: no such data log")
    conn = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return closing(conn)
