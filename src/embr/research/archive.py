"""Archive and verify a frozen IV baseline.

``archive_baseline`` freezes one run of ``res.iv_contract_daily`` as a named, immutable baseline:
  * a logical (row-content) md5 over the run's rows, independent of file formats and engine versions;
  * a Parquet snapshot in ``data/exports`` with its sha256 (git-ignored; the checksum is what gets committed);
  * the validation CSVs for that run, copied next to the manifest with sha256 each;
  * sha256 of the methodology, SQL and code that produced it, plus the git commit when available;
  * a row in ``res.iv_baseline_registry`` and a view ``res.<label>`` over exactly that run.
``verify_baseline`` recomputes the logical checksum and file hashes and reports any drift.
A label can be archived once; ``run_iv`` refuses new frozen runs under an archived methodology version.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
import shutil
import subprocess
from pathlib import Path

import duckdb

from ..config import Settings

log = logging.getLogger(__name__)

_LABEL = re.compile(r"^[a-z][a-z0-9_]*$")

# Changing any of these changes (or could change) the dataset: drift is a verification FAILURE.
DATASET_FILES = (
    "config/methodology.yaml", "config/universe.yaml", "config/settings.yaml",
    "sql/02_canonical/research_views.sql", "sql/04_features/iv_inputs.sql",
    "src/embr/volatility/black76.py", "src/embr/volatility/iv_solver.py", "src/embr/research/iv.py",
)
# Reporting/documentation: may legitimately improve later (e.g. a better validation query). Drift is only a NOTE.
REPORTING_FILES = (
    "sql/05_iv_validation/iv_checks.sql", "src/embr/research/iv_validation.py",
    "research/audit/iv_methodology.md", "research/audit/iv_validation_findings.md",
)

_REGISTRY_DDL = """
CREATE TABLE IF NOT EXISTS res.iv_baseline_registry (
    label VARCHAR PRIMARY KEY, run_id VARCHAR NOT NULL, methodology_version VARCHAR NOT NULL,
    n_rows BIGINT NOT NULL, logical_md5 VARCHAR NOT NULL, manifest_path VARCHAR NOT NULL, archived_at TIMESTAMP NOT NULL)
"""

_LOGICAL_MD5 = """
SELECT count(*), md5(string_agg(concat_ws('|',
    rate_scenario, CAST(iv_row_id AS VARCHAR), CAST(instrument_key AS VARCHAR), CAST(trade_date AS VARCHAR),
    solver_status, coalesce(CAST(round(iv, 12) AS VARCHAR), 'NULL'), coalesce(CAST(round(premium, 8) AS VARCHAR), 'NULL'),
    coalesce(CAST(round(fut_close, 8) AS VARCHAR), 'NULL')), chr(10) ORDER BY rate_scenario, iv_row_id))
FROM res.iv_contract_daily WHERE run_id = ?
"""


class ArchiveError(RuntimeError):
    pass


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def logical_checksum(con: duckdb.DuckDBPyConnection, run_id: str) -> tuple[int, str]:
    n, md5 = con.execute(_LOGICAL_MD5, [run_id]).fetchone()
    if not n:
        raise ArchiveError(f"No rows for run_id {run_id!r} in res.iv_contract_daily.")
    return int(n), md5


def default_label(version: str) -> str:
    return "iv_v" + re.sub(r"[^0-9a-z]+", "_", version.lower()).strip("_")


def _git(root: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def _run_facts(con: duckdb.DuckDBPyConnection, run_id: str) -> dict:
    rows = con.execute(
        "SELECT methodology_version, methodology_frozen, count(*) FROM res.iv_contract_daily WHERE run_id = ? GROUP BY ALL",
        [run_id]).fetchall()
    if len(rows) != 1:
        raise ArchiveError(f"Run {run_id!r} must have exactly one (methodology_version, frozen) pair; found {rows}.")
    version, frozen, _ = rows[0]
    if not frozen:
        raise ArchiveError(f"Run {run_id!r} was an unfrozen/exploratory run; only frozen runs can be archived as baselines.")
    per = con.execute(
        "SELECT rate_scenario, rate, count(*) AS n_rows, count(*) FILTER (WHERE iv_eligible) AS n_eligible, "
        "count(*) FILTER (WHERE solver_status = 'OK') AS n_solved FROM res.iv_contract_daily WHERE run_id = ? "
        "GROUP BY ALL ORDER BY rate_scenario", [run_id]).fetchall()
    status = con.execute(
        "SELECT solver_status, count(*) FROM res.iv_contract_daily WHERE run_id = ? AND rate_scenario = 'base' "
        "GROUP BY ALL ORDER BY ALL", [run_id]).fetchall()
    return {"methodology_version": version,
            "scenarios": [dict(zip(("rate_scenario", "rate", "n_rows", "n_eligible", "n_solved"), r)) for r in per],
            "base_status_counts": {k: v for k, v in status}}


def archive_baseline(con: duckdb.DuckDBPyConnection, settings: Settings, run_id: str, label: str | None = None) -> dict:
    facts = _run_facts(con, run_id)
    label = label or default_label(facts["methodology_version"])
    if not _LABEL.match(label):
        raise ArchiveError(f"label {label!r} must match {_LABEL.pattern}")
    con.execute("CREATE SCHEMA IF NOT EXISTS res")
    con.execute(_REGISTRY_DDL)
    if con.execute("SELECT count(*) FROM res.iv_baseline_registry WHERE label = ? OR methodology_version = ?",
                   [label, facts["methodology_version"]]).fetchone()[0]:
        raise ArchiveError(f"Baseline {label!r} / version {facts['methodology_version']!r} is already archived; "
                           "baselines are immutable. Use a new methodology version and label.")

    val_src = settings.path("audit_dir") / f"iv_validation_{run_id}"
    csvs = sorted(val_src.glob("*.csv")) if val_src.is_dir() else []
    if not csvs:
        raise ArchiveError(f"No validation CSVs at {val_src}. Run scripts/run_iv_validation.py --run-id {run_id} first.")

    base_dir = settings.path("audit_dir") / "baselines" / label
    if base_dir.exists():
        raise ArchiveError(f"{base_dir} already exists; refusing to overwrite an archived baseline.")
    (base_dir / "validation").mkdir(parents=True)
    for f in csvs:
        shutil.copy2(f, base_dir / "validation" / f.name)

    n_rows, md5 = logical_checksum(con, run_id)
    exports = settings.path("exports_dir")
    exports.mkdir(parents=True, exist_ok=True)
    parquet = exports / f"{label}__{run_id}.parquet"
    _copy_parquet(con, run_id, parquet)

    def _hashes(rels):
        return {rel: (sha256_file(settings.root / rel) if (settings.root / rel).is_file() else None) for rel in rels}

    dataset_files, reporting_files = _hashes(DATASET_FILES), _hashes(REPORTING_FILES)
    manifest = {
        "label": label, "run_id": run_id, "archived_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        **facts,
        "logical_row_checksum": {"algorithm": "md5 of ordered '|'-joined key fields (see archive.py _LOGICAL_MD5)",
                                 "n_rows": n_rows, "md5": md5},
        "parquet_snapshot": {"path": str(parquet.relative_to(settings.root)) if parquet.is_relative_to(settings.root) else str(parquet),
                             "sha256": sha256_file(parquet), "git_tracked": False},
        "validation_csvs": {f.name: sha256_file(base_dir / "validation" / f.name) for f in csvs},
        "dataset_files_sha256": dataset_files,
        "reporting_files_sha256": reporting_files,
        "missing_files": [k for d in (dataset_files, reporting_files) for k, v in d.items() if v is None],
        "git_commit": _git(settings.root, "rev-parse", "HEAD"),
        "git_dirty": bool(_git(settings.root, "status", "--porcelain")),
    }
    manifest_path = base_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")

    con.execute("INSERT INTO res.iv_baseline_registry VALUES (?, ?, ?, ?, ?, ?, now()::TIMESTAMP)",
                [label, run_id, facts["methodology_version"], n_rows, md5, str(manifest_path)])
    con.execute(f"CREATE OR REPLACE VIEW res.{label} AS SELECT * FROM res.iv_contract_daily WHERE run_id = '{run_id}'")
    log.info("Archived baseline %s (run %s, %s rows, md5 %s)", label, run_id, f"{n_rows:,}", md5)
    return manifest


def _copy_parquet(con: duckdb.DuckDBPyConnection, run_id: str, path: Path) -> None:
    safe = run_id.replace("'", "''")
    con.execute(f"COPY (SELECT * FROM res.iv_contract_daily WHERE run_id = '{safe}' ORDER BY rate_scenario, iv_row_id) "
                f"TO '{path.as_posix()}' (FORMAT PARQUET)")


def verify_baseline(con: duckdb.DuckDBPyConnection, settings: Settings, label: str) -> dict:
    """Return {'ok': bool, 'problems': [...]}; never modifies anything."""
    try:
        row = con.execute("SELECT run_id, n_rows, logical_md5, manifest_path FROM res.iv_baseline_registry WHERE label = ?",
                          [label]).fetchone()
    except duckdb.Error as exc:
        raise ArchiveError(f"Registry unavailable: {exc}") from exc
    if not row:
        raise ArchiveError(f"No baseline {label!r} in res.iv_baseline_registry.")
    run_id, n_reg, md5_reg, manifest_path = row
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    problems: list[str] = []
    n_now, md5_now = logical_checksum(con, run_id)
    if (n_now, md5_now) != (n_reg, md5_reg):
        problems.append(f"rows changed in DB: registry ({n_reg}, {md5_reg}) vs now ({n_now}, {md5_now})")
    if manifest["logical_row_checksum"]["md5"] != md5_reg:
        problems.append("manifest md5 differs from registry md5")
    snap = settings.root / manifest["parquet_snapshot"]["path"]
    if snap.is_file():
        if sha256_file(snap) != manifest["parquet_snapshot"]["sha256"]:
            problems.append(f"parquet snapshot hash differs: {snap}")
    else:
        problems.append(f"parquet snapshot missing: {snap}")
    base_dir = Path(manifest_path).parent
    for name, digest in manifest["validation_csvs"].items():
        f = base_dir / "validation" / name
        if not f.is_file() or sha256_file(f) != digest:
            problems.append(f"validation CSV changed or missing: {name}")
    notes: list[str] = []
    for group, sink in (("dataset_files_sha256", problems), ("reporting_files_sha256", notes)):
        for rel, digest in manifest[group].items():
            p = settings.root / rel
            if (sha256_file(p) if p.is_file() else None) != digest:
                sink.append(("dataset file changed since archive: " if sink is problems else "reporting file changed since archive: ") + rel)
    return {"ok": not problems, "problems": problems, "notes": notes, "label": label, "run_id": run_id}
