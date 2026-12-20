import pytest

from embr.ingestion.canonical import build_canonical
from embr.ingestion.extract import run_extraction
from embr.research import views as rv
from embr.runs import start_run


@pytest.fixture()
def hand_built(con, settings):
    run_extraction(con, settings, start_run(con, "test", settings.config_version))
    build_canonical(con, settings)
    con.execute("CREATE SCHEMA IF NOT EXISTS ref")
    con.execute("""CREATE OR REPLACE TABLE ref.expiry_date_map AS
        SELECT * FROM (VALUES ('NIFTY', DATE '2024-01-25', DATE '2024-01-24', 'holiday shift'),
                              ('BANKNIFTY', DATE '2024-01-25', DATE '2024-01-24', 'it''s quoted')) t(ticker, raw_expiry, normalised_expiry, reason)""")
    con.execute("""CREATE OR REPLACE VIEW research.opt_eod_normalised AS
        SELECT o.*, COALESCE(m.normalised_expiry, o.expiry) AS normalised_expiry
        FROM canon.opt_eod o LEFT JOIN ref.expiry_date_map m ON m.ticker = o.ticker AND m.raw_expiry = o.expiry""")
    con.execute("""CREATE OR REPLACE VIEW research.fut_eod_normalised AS
        SELECT f.*, COALESCE(m.normalised_expiry, f.expiry) AS normalised_expiry
        FROM canon.fut_eod f LEFT JOIN ref.expiry_date_map m ON m.ticker = f.ticker AND m.raw_expiry = f.expiry""")
    con.execute("CREATE OR REPLACE VIEW research.opt_monthly_1m AS SELECT * FROM research.opt_eod_normalised WHERE days_to_expiry <= 30")
    return con


def _snapshot(con):
    return {
        "map": con.execute("SELECT * FROM ref.expiry_date_map ORDER BY ALL").fetchall(),
        "opt": con.execute("SELECT * FROM main.opt_eod_normalised ORDER BY ALL").fetchall(),
        "fut": con.execute("SELECT * FROM main.fut_eod_normalised ORDER BY ALL").fetchall(),
        "m1": con.execute("SELECT * FROM main.opt_monthly_1m ORDER BY ALL").fetchall(),
    }


def test_export_then_rebuild_is_identical(hand_built, tmp_path):
    con = hand_built
    before = _snapshot(con)
    out = tmp_path / "research_views.sql"
    path, exported = rv.export_research_views(con, out)
    assert exported == ["opt_eod_normalised", "fut_eod_normalised", "opt_monthly_1m"]  # 3m absent: reported, not invented
    text = path.read_text()
    assert "missing: opt_monthly_3m" in text and "it''s quoted" in text

    for v in ("opt_monthly_1m", "fut_eod_normalised", "opt_eod_normalised"):
        con.execute(f"DROP VIEW main.{v}")
    con.execute("DROP TABLE ref.expiry_date_map")

    rv.build_research_views(con, out)
    assert _snapshot(con) == before
    assert con.execute("SELECT count(*) FROM ref.expiry_date_map WHERE normalised_expiry <> raw_expiry").fetchone()[0] == 2


def test_empty_map_is_refused(hand_built, tmp_path):
    hand_built.execute("DELETE FROM ref.expiry_date_map")
    with pytest.raises(rv.ResearchViewsError, match="empty"):
        rv.export_research_views(hand_built, tmp_path / "x.sql")


def test_build_without_exported_file_is_actionable(hand_built, tmp_path):
    with pytest.raises(rv.ResearchViewsError, match="export_research_views"):
        rv.build_research_views(hand_built, tmp_path / "missing.sql")
