import dataclasses

import duckdb
import pytest

from embr.config import ConfigError, PROJECT_ROOT, load_settings
from embr.db import attach_source, connect, init_db, split_blocks, used_params


def test_source_path_required():
    s = load_settings(root=PROJECT_ROOT, env={})
    assert s.source_db_path is None
    assert s.research_db_path == PROJECT_ROOT / "data" / "research.duckdb"
    with pytest.raises(ConfigError, match="SOURCE_DB_PATH"):
        s.require_source_path()


def test_env_overrides_and_version(tmp_path):
    s = load_settings(root=PROJECT_ROOT, env={"SOURCE_DB_PATH": str(tmp_path / "a.duckdb"),
                                              "RESEARCH_DB_PATH": str(tmp_path / "r.duckdb")})
    assert s.research_db_path == tmp_path / "r.duckdb"
    assert s.config_version.startswith("0.1.0+") and len(s.config_hash) == 64


def test_tickers_and_params():
    s = load_settings(root=PROJECT_ROOT, env={})
    assert s.tickers() == ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"]
    assert s.tickers(["primary"]) == ["NIFTY", "BANKNIFTY"]
    p = s.sql_params()
    assert p["price_floor"] == 0.05 and p["min_dte_candidates"] == [5, 7, 10]
    with pytest.raises(ConfigError):
        s.tickers(["nope"])


def test_attach_is_read_only(settings, con):
    with pytest.raises(duckdb.Error):
        con.execute("CREATE TABLE src.should_fail (x INT)")
    with pytest.raises(duckdb.Error):
        con.execute("DELETE FROM src.instruments")


def test_same_file_rejected(settings):
    s = dataclasses.replace(settings, source_db_path=settings.research_db_path)
    c = duckdb.connect(":memory:")
    settings.research_db_path.touch()
    with pytest.raises(ConfigError, match="same file"):
        attach_source(c, s)


def test_split_blocks_and_params():
    blocks = split_blocks("-- name: a\n-- table: t\nSELECT $x;\n-- name: b\nSELECT 2;", "d")
    assert [b.name for b in blocks] == ["a", "b"] and blocks[0].table == "t"
    assert used_params("SELECT $x -- $y\n", {"x": 1, "y": 2}) == {"x": 1}
    with pytest.raises(KeyError):
        used_params("SELECT $z", {})
