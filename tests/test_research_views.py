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
    assert "missing: monthly_expiry_windows, opt_monthly_3m" in text and "it''s quoted" in text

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


def test_portable_catalog_rewrites_only_catalog_prefixes():
    sql = 'SELECT * FROM research.opt_eod_normalised o JOIN research."monthly_expiry_windows" w ON 1=1 WHERE x = \'research.keep\' AND my_research.t'
    out = rv.portable_catalog(sql, "research")
    assert "FROM main.opt_eod_normalised" in out and 'main."monthly_expiry_windows"' in out and "my_research.t" in out


def test_windows_base_table_is_exported_before_dependent_views(hand_built, tmp_path):
    con = hand_built
    con.execute("""CREATE OR REPLACE TABLE main.monthly_expiry_windows AS
        SELECT 'NIFTY' AS ticker, expiry AS current_expiry, expiry - 28 AS previous_expiry, expiry - 90 AS third_previous_expiry
        FROM (SELECT DISTINCT expiry FROM canon.opt_eod WHERE ticker = 'NIFTY')""")
    con.execute("""CREATE OR REPLACE VIEW research.opt_monthly_3m AS
        SELECT o.*, w.third_previous_expiry AS window_start_expiry FROM research.opt_eod_normalised o
        JOIN main.monthly_expiry_windows w ON o.ticker = w.ticker AND o.normalised_expiry = w.current_expiry""")
    n_before = con.execute("SELECT count(*) FROM main.opt_monthly_3m").fetchone()[0]
    n_windows = con.execute("SELECT count(*) FROM main.monthly_expiry_windows").fetchone()[0]
    assert n_before > 0
    path, exported = rv.export_research_views(con, tmp_path / "v.sql")
    assert exported.index("monthly_expiry_windows") < exported.index("opt_monthly_3m")
    text = path.read_text()
    assert text.index("-- name: monthly_expiry_windows") < text.index("-- name: opt_monthly_3m") and "missing: none" in text
    for v in ("opt_monthly_3m", "opt_monthly_1m", "fut_eod_normalised", "opt_eod_normalised"):
        con.execute(f"DROP VIEW main.{v}")
    con.execute("DROP TABLE main.monthly_expiry_windows")
    con.execute("DROP TABLE ref.expiry_date_map")
    rv.build_research_views(con, path)
    assert con.execute("SELECT count(*) FROM main.monthly_expiry_windows").fetchone()[0] == n_windows
    assert con.execute("SELECT count(*) FROM main.opt_monthly_3m").fetchone()[0] == n_before


def test_only_export_leaves_main_file_untouched_and_replays_first(hand_built, tmp_path, monkeypatch):
    con = hand_built
    con.execute("""CREATE OR REPLACE TABLE main.monthly_expiry_windows AS
        SELECT 'NIFTY' AS ticker, expiry AS current_expiry, expiry - 28 AS previous_expiry, expiry - 90 AS third_previous_expiry
        FROM (SELECT DISTINCT expiry FROM canon.opt_eod WHERE ticker = 'NIFTY')""")
    con.execute("""CREATE OR REPLACE VIEW research.opt_monthly_3m AS
        SELECT o.*, w.third_previous_expiry AS window_start_expiry FROM research.opt_eod_normalised o
        JOIN main.monthly_expiry_windows w ON o.ticker = w.ticker AND o.normalised_expiry = w.current_expiry""")
    n = con.execute("SELECT count(*) FROM main.opt_monthly_3m").fetchone()[0]
    full, _ = rv.export_research_views(con, tmp_path / "research_views.sql")
    # emulate an OLDER committed main file that lacks the windows object
    old = full.read_text().split("-- name: monthly_expiry_windows")
    rest = old[1].split("-- name: opt_monthly_1m", 1)[1]
    (tmp_path / "research_views.sql").write_text(old[0] + "-- name: opt_monthly_1m" + rest)
    before = (tmp_path / "research_views.sql").read_bytes()
    win, exported = rv.export_research_views(con, tmp_path / "research_windows.sql", only=("monthly_expiry_windows",))
    assert exported == ["monthly_expiry_windows"] and "expiry_date_map" not in win.read_text() and "opt_monthly_1m" not in win.read_text()
    assert (tmp_path / "research_views.sql").read_bytes() == before            # the archived file is not rewritten
    for v in ("opt_monthly_3m", "opt_monthly_1m", "fut_eod_normalised", "opt_eod_normalised"):
        con.execute(f"DROP VIEW main.{v}")
    con.execute("DROP TABLE main.monthly_expiry_windows"); con.execute("DROP TABLE ref.expiry_date_map")
    monkeypatch.setattr(rv, "SQL_DIR", tmp_path)
    monkeypatch.setattr(rv, "RELATIVE_PATH", "research_views.sql")
    monkeypatch.setattr(rv, "WINDOWS_RELATIVE_PATH", "research_windows.sql")
    # the old main file replays opt_monthly_3m? it was cut before it only when absent; windows must exist first for opt_monthly_1m's dependants
    rv.build_research_views(con)
    assert con.execute("SELECT count(*) FROM main.monthly_expiry_windows").fetchone()[0] > 0
    assert con.execute("SELECT count(*) FROM main.opt_monthly_1m").fetchone()[0] > 0
