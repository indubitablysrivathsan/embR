import dataclasses

import pytest

from embr.ingestion.canonical import build_canonical
from embr.ingestion.extract import run_extraction
from embr.research import archive as ar
from embr.research.iv import IVStageError, run_iv
from embr.research.iv_validation import run_iv_validation
from embr.runs import start_run

RUN = "20261220T202020Z-test"


@pytest.fixture()
def frozen_run(con, settings):
    run_extraction(con, settings, start_run(con, "test", settings.config_version))
    build_canonical(con, settings)
    con.execute("CREATE OR REPLACE VIEW main.fut_eod_normalised AS SELECT *, expiry AS normalised_expiry FROM canon.fut_eod")
    con.execute("CREATE OR REPLACE VIEW main.opt_monthly_1m AS SELECT *, expiry AS normalised_expiry FROM canon.opt_eod")
    m = {**settings.methodology, "iv": {**settings.methodology["iv"], "iv_methodology_frozen": True}}
    s = dataclasses.replace(settings, methodology=m)
    run_iv(con, s, RUN)
    return con, s


def test_requires_validation_csvs_first(frozen_run):
    con, s = frozen_run
    with pytest.raises(ar.ArchiveError, match="run_iv_validation"):
        ar.archive_baseline(con, s, RUN)


def test_archive_verify_and_immutability(frozen_run):
    con, s = frozen_run
    run_iv_validation(con, s, RUN)
    m = ar.archive_baseline(con, s, RUN)
    assert m["label"] == ar.default_label(m["methodology_version"]) == "iv_v0_1_0_proposed"
    base = s.path("audit_dir") / "baselines" / m["label"]
    assert (base / "manifest.json").is_file() and len(list((base / "validation").glob("*.csv"))) == 8
    assert con.execute(f"SELECT count(*) FROM res.{m['label']}").fetchone()[0] == m["logical_row_checksum"]["n_rows"]
    assert ar.verify_baseline(con, s, m["label"])["ok"]

    # cannot re-archive, cannot overwrite the folder, cannot produce a second frozen run under the same version
    with pytest.raises(ar.ArchiveError, match="already archived"):
        ar.archive_baseline(con, s, RUN)
    with pytest.raises(IVStageError, match="immutable"):
        run_iv(con, s, "20261221T000000Z-again")
    # exploratory runs under the same version string are still allowed (and stamped)
    run_iv(con, dataclasses.replace(s, methodology={**s.methodology, "iv": {**s.methodology["iv"], "iv_methodology_frozen": False}}),
           "20261221T000000Z-explore", allow_unfrozen=True)
    assert ar.verify_baseline(con, s, m["label"])["ok"]  # baseline rows unaffected by the later run


def test_verify_detects_tampering(frozen_run):
    con, s = frozen_run
    run_iv_validation(con, s, RUN)
    m = ar.archive_baseline(con, s, RUN)
    con.execute("UPDATE res.iv_contract_daily SET iv = iv * 1.01 WHERE run_id = ? AND iv IS NOT NULL", [RUN])
    res = ar.verify_baseline(con, s, m["label"])
    assert not res["ok"] and any("rows changed in DB" in p for p in res["problems"])


def test_verify_flags_dataset_file_drift_but_only_notes_reporting_drift(frozen_run):
    con, s = frozen_run
    run_iv_validation(con, s, RUN)
    m = ar.archive_baseline(con, s, RUN)
    rep = s.root / "research/audit/iv_methodology.md"
    rep.parent.mkdir(parents=True, exist_ok=True)
    rep.write_text("edited")
    assert ar.verify_baseline(con, s, m["label"])["ok"]
    cfg = s.root / "config/methodology.yaml"
    cfg.write_text(cfg.read_text() + "\n# edited\n")
    res = ar.verify_baseline(con, s, m["label"])
    assert not res["ok"] and any("methodology.yaml" in p for p in res["problems"])


def test_unfrozen_run_cannot_be_archived(con, settings):
    run_extraction(con, settings, start_run(con, "test", settings.config_version))
    build_canonical(con, settings)
    con.execute("CREATE OR REPLACE VIEW main.fut_eod_normalised AS SELECT *, expiry AS normalised_expiry FROM canon.fut_eod")
    con.execute("CREATE OR REPLACE VIEW main.opt_monthly_1m AS SELECT *, expiry AS normalised_expiry FROM canon.opt_eod")
    run_iv(con, settings, "run-x", allow_unfrozen=True)
    with pytest.raises(ar.ArchiveError, match="unfrozen"):
        ar.archive_baseline(con, settings, "run-x")
