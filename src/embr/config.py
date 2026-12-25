"""Configuration loading: YAML files plus environment (.env) for local paths."""
from __future__ import annotations

import hashlib
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_FILES = ("settings.yaml", "universe.yaml", "methodology.yaml")
# Loaded when present. Kept out of methodology.yaml so the frozen IV baseline's methodology file stays byte-identical.
OPTIONAL_CONFIG_FILES = ("variance_audit.yaml", "variance_pilot.yaml")


class ConfigError(RuntimeError):
    """Raised for missing or invalid configuration, with an actionable message."""


def load_dotenv(path: Path, environ: dict[str, str]) -> None:
    """Minimal .env parser. Existing environment variables win."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip().strip('"').strip("'")
        environ.setdefault(key.strip(), value)


def _flatten_leaves(node: Mapping[str, Any], out: dict[str, Any]) -> None:
    for key, value in node.items():
        if isinstance(value, Mapping):
            _flatten_leaves(value, out)
        else:
            if key in out:
                raise ConfigError(f"Duplicate leaf key '{key}' in methodology.yaml; names must be unique.")
            out[key] = value


@dataclass(frozen=True)
class Settings:
    root: Path
    source_db_path: Path | None
    research_db_path: Path
    settings: dict
    universe: dict
    methodology: dict
    config_hash: str
    log_level: str = "INFO"
    variance_audit: dict = field(default_factory=dict)
    variance_pilot: dict = field(default_factory=dict)

    # ---- versions -------------------------------------------------------
    @property
    def config_version(self) -> str:
        return f"{self.settings.get('config_version', '0')}+{self.config_hash[:8]}"

    # ---- paths ----------------------------------------------------------
    def path(self, key: str) -> Path:
        p = self.root / self.settings["paths"][key]
        p.mkdir(parents=True, exist_ok=True)
        return p

    def require_source_path(self) -> Path:
        if self.source_db_path is None:
            raise ConfigError(
                "SOURCE_DB_PATH is not set. Copy .env.example to .env and set SOURCE_DB_PATH "
                "to the candL DuckDB file (it is opened read-only)."
            )
        if not self.source_db_path.is_file():
            raise ConfigError(f"SOURCE_DB_PATH does not point to a file: {self.source_db_path}")
        return self.source_db_path

    # ---- universe -------------------------------------------------------
    def tickers(self, groups: list[str] | None = None) -> list[str]:
        groups = groups or self.universe["extract_groups"]
        known = self.universe["groups"]
        bad = [g for g in groups if g not in known]
        if bad:
            raise ConfigError(f"Unknown universe group(s) {bad}; available: {sorted(known)}")
        seen: list[str] = []
        for g in groups:
            for t in known[g]:
                if t not in seen:
                    seen.append(t)
        return seen

    @property
    def option_type(self) -> str:
        return self.universe["instrument_types"]["index_options"]

    @property
    def future_type(self) -> str:
        return self.universe["instrument_types"]["index_futures"]

    # ---- SQL parameters -------------------------------------------------
    def sql_params(self, groups: list[str] | None = None) -> dict[str, Any]:
        """All named parameters available to SQL files ($name)."""
        params: dict[str, Any] = {}
        _flatten_leaves(self.methodology, params)
        _flatten_leaves(self.variance_audit, params)  # raises on a leaf name that also exists in methodology.yaml
        _flatten_leaves(self.variance_pilot, params)
        ex = self.settings["extract"]
        params.update(
            tickers=self.tickers(groups),
            instrument_types=[self.option_type, self.future_type],
            option_type=self.option_type,
            future_type=self.future_type,
            start_date=ex.get("start_date") or "1900-01-01",
            end_date=ex.get("end_date") or "9999-12-31",
        )
        return params


def _config_hash(config_dir: Path) -> str:
    h = hashlib.sha256()
    for name in CONFIG_FILES:
        h.update(name.encode())
        h.update((config_dir / name).read_bytes().replace(b"\r\n", b"\n"))
    for name in OPTIONAL_CONFIG_FILES:  # contributes only when present, so existing hashes are unchanged
        if (config_dir / name).is_file():
            h.update(name.encode())
            h.update((config_dir / name).read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()


def load_settings(root: Path | None = None, env: Mapping[str, str] | None = None) -> Settings:
    """Load configuration. If ``env`` is given it is used as-is (no .env, no os.environ)."""
    root = Path(root) if root else PROJECT_ROOT
    config_dir = root / "config"
    for name in CONFIG_FILES:
        if not (config_dir / name).is_file():
            raise ConfigError(f"Missing config file: {config_dir / name}")

    if env is None:
        environ = dict(os.environ)
        load_dotenv(root / ".env", environ)
    else:
        environ = dict(env)

    def _yaml(name: str) -> dict:
        with open(config_dir / name, encoding="utf-8") as fh:
            return yaml.safe_load(fh) or {}

    settings = _yaml("settings.yaml")

    def _path(value: str) -> Path:
        p = Path(os.path.expandvars(value)).expanduser()
        return p if p.is_absolute() else root / p

    src = environ.get("SOURCE_DB_PATH", "").strip()
    research = environ.get("RESEARCH_DB_PATH", "").strip() or settings["paths"]["research_db_default"]
    return Settings(
        root=root,
        source_db_path=_path(src) if src else None,
        research_db_path=_path(research),
        settings=settings,
        universe=_yaml("universe.yaml"),
        methodology=_yaml("methodology.yaml"),
        variance_audit=_yaml("variance_audit.yaml") if (config_dir / "variance_audit.yaml").is_file() else {},
        variance_pilot=_yaml("variance_pilot.yaml") if (config_dir / "variance_pilot.yaml").is_file() else {},
        config_hash=_config_hash(config_dir),
        log_level=environ.get("EMBR_LOG_LEVEL", "INFO").upper(),
    )


def setup_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
