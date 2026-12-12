"""Centralized application configuration and secret loading for CareerLens AI."""

from __future__ import annotations

import hashlib
import os
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


def _default_project_root() -> Path:
    """Resolve the careerlens_app root directory from package location."""
    return Path(__file__).resolve().parents[2]


def _read_dotenv_file(env_path: Path) -> dict[str, str]:
    """Read key-value pairs from a .env file without mutating process globals."""
    if not env_path.is_file():
        return {}
    raw = dotenv_values(env_path)
    return {k: v for k, v in raw.items() if k and v is not None}


def _read_secrets_toml(secrets_path: Path) -> dict[str, Any]:
    """Read Streamlit secrets.toml if present on disk."""
    if not secrets_path.is_file():
        return {}
    with secrets_path.open("rb") as fh:
        data = tomllib.load(fh)
    return data if isinstance(data, dict) else {}


def _coerce_mapping(obj: Any) -> dict[str, Any]:
    if hasattr(obj, "to_dict"):
        obj = obj.to_dict()
    if isinstance(obj, Mapping):
        return {
            str(k): (_coerce_mapping(v) if isinstance(v, Mapping) else v)
            for k, v in obj.items()
        }
    return {}


def _read_st_secrets() -> dict[str, Any]:
    """Read live Streamlit Cloud st.secrets safely without requiring a local file."""
    try:
        import streamlit as st

        raw = st.secrets
        return _coerce_mapping(raw)
    except Exception:
        return {}


def compute_runtime_secrets_fingerprint(project_root: Path | None = None) -> str:
    """Return a non-secret SHA-256 digest reflecting current credential availability/changes."""
    root = (project_root or _default_project_root()).resolve()
    env_map = _read_dotenv_file(root / ".env")
    toml_map = _read_secrets_toml(root / ".streamlit" / "secrets.toml")
    cloud_secrets = _read_st_secrets()
    watched_keys = (
        ("ADZUNA_APP_ID", "adzuna", "app_id"),
        ("ADZUNA_APP_KEY", "adzuna", "app_key"),
        ("JOOBLE_API_KEY", "jooble", "api_key"),
        ("GEMINI_API_KEY", "gemini", "api_key"),
        ("GEMINI_MODEL", "gemini", "model"),
        ("CAREERLENS_GEMINI_MODEL", "gemini", "model"),
        ("CODE_SANDBOX_URL", "sandbox", "url"),
        ("PISTON_API_URL", "sandbox", "url"),
        ("CAREERLENS_DB_PATH", "storage", "db_path"),
    )
    h = hashlib.sha256()
    for env_key, section, toml_key in watched_keys:
        val = os.environ.get(env_key) or env_map.get(env_key) or ""
        if not str(val).strip():
            for src in (toml_map, cloud_secrets):
                candidate = src.get(env_key)
                if not isinstance(candidate, str) or not candidate.strip():
                    sec = src.get(section) or src.get(section.upper())
                    if isinstance(sec, Mapping):
                        candidate = sec.get(toml_key) or sec.get(env_key)
                if isinstance(candidate, str) and candidate.strip():
                    val = candidate
                    break
        h.update(f"{env_key}={str(val).strip()}\n".encode())
    return h.hexdigest()[:16]


_PLACEHOLDER_VALUES: frozenset[str] = frozenset(
    {"YOUR_API_KEY", "YOUR_SUPPORTED_MODEL", "REPLACE_ME", "CHANGEME"}
)


def _clean_secret(value: str | None) -> SecretStr | None:
    """Normalize empty or placeholder credential strings to None."""
    if value is None:
        return None
    stripped = value.strip()
    if not stripped or stripped.upper() in _PLACEHOLDER_VALUES:
        return None
    return SecretStr(stripped)


def _clean_model_name(value: str | None, default: str = "gemini-2.5-flash") -> str:
    """Return configured Gemini model identifier, ignoring template placeholders."""
    if value is None:
        return default
    stripped = value.strip()
    if not stripped or stripped.upper() in _PLACEHOLDER_VALUES:
        return default
    return stripped


class AppSettings(BaseModel):
    """Validated runtime settings for CareerLens AI."""

    model_config = ConfigDict(frozen=True)

    project_root: Path = Field(default_factory=_default_project_root)
    env: Literal["development", "testing", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    db_path: Path = Path("data/careerlens.db")
    raw_data_dir: Path = Path("data/raw")
    processed_data_dir: Path = Path("data/processed")
    uploads_dir: Path = Path("data/uploads")
    backups_dir: Path = Path("backups")
    logs_dir: Path = Path("logs")

    adzuna_app_id: SecretStr | None = None
    adzuna_app_key: SecretStr | None = None
    jooble_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-2.5-flash"
    code_sandbox_url: str | None = None

    admin_bootstrap_username: str | None = None
    admin_bootstrap_email: str | None = None

    job_cache_ttl_seconds: int = Field(default=21600, ge=60, le=86400)
    http_timeout_seconds: float = Field(default=10.0, ge=1.0, le=60.0)

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: Any) -> str:
        return str(value).strip().upper()

    @field_validator("env", mode="before")
    @classmethod
    def _normalize_env(cls, value: Any) -> str:
        return str(value).strip().lower()

    @field_validator("admin_bootstrap_username", "admin_bootstrap_email", mode="before")
    @classmethod
    def _normalize_optional_str(cls, value: Any) -> str | None:
        if value is None:
            return None
        stripped = str(value).strip()
        return stripped or None

    def model_post_init(self, __context: Any) -> None:
        """Resolve relative runtime paths against project_root cleanly."""
        root = self.project_root.resolve()
        object.__setattr__(self, "project_root", root)
        for attr in (
            "db_path",
            "raw_data_dir",
            "processed_data_dir",
            "uploads_dir",
            "backups_dir",
            "logs_dir",
        ):
            p = getattr(self, attr)
            resolved = p if p.is_absolute() else (root / p)
            object.__setattr__(self, attr, resolved.resolve())

    @property
    def has_adzuna_credentials(self) -> bool:
        """Return True only when both Adzuna credentials are non-empty."""
        return bool(
            self.adzuna_app_id
            and self.adzuna_app_id.get_secret_value()
            and self.adzuna_app_key
            and self.adzuna_app_key.get_secret_value()
        )

    @property
    def has_jooble_credentials(self) -> bool:
        """Return True only when a non-empty Jooble India API key is configured."""
        return bool(self.jooble_api_key and self.jooble_api_key.get_secret_value())

    @property
    def has_gemini_credentials(self) -> bool:
        """Return True only when a non-empty Gemini API key is configured."""
        return bool(self.gemini_api_key and self.gemini_api_key.get_secret_value())

    @property
    def has_code_sandbox(self) -> bool:
        """Return True only when an external HTTP(S) code sandbox endpoint is configured."""
        val = str(self.code_sandbox_url or "").strip().lower()
        return val.startswith("https://") or val.startswith("http://")

    @property
    def configured_job_providers(self) -> tuple[str, ...]:
        """List providers whose required configuration is currently available."""
        providers: list[str] = []
        if self.has_adzuna_credentials:
            providers.append("adzuna")
        if self.has_jooble_credentials:
            providers.append("jooble")
        providers.append("jobsforce")  # Public zero-auth Indian IT feed (120 req/min limit)
        providers.append("remotive")  # Public zero-auth remote IT feed (cached <= 4/day)
        return tuple(providers)

    def secret_values(self) -> tuple[str, ...]:
        """Return raw non-empty secrets for log redaction filters."""
        values: list[str] = []
        for field_val in (
            self.adzuna_app_id,
            self.adzuna_app_key,
            self.jooble_api_key,
            self.gemini_api_key,
        ):
            if field_val is not None:
                raw = field_val.get_secret_value()
                if len(raw) >= 4:
                    values.append(raw)
        return tuple(values)

    def ensure_runtime_directories(self) -> None:
        """Create required writable runtime directories if missing."""
        for directory in (
            self.db_path.parent,
            self.raw_data_dir,
            self.processed_data_dir,
            self.uploads_dir,
            self.backups_dir,
            self.logs_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)


def load_settings(
    *,
    project_root: Path | None = None,
    env_file: Path | None = None,
    secrets_file: Path | None = None,
    environ: dict[str, str] | None = None,
) -> AppSettings:
    """Load validated settings from environment, .env, and .streamlit/secrets.toml.

    Precedence (highest to lowest):
    1. Environment variables (`environ` or `os.environ`)
    2. `.env` file values
    3. `.streamlit/secrets.toml` / `st.secrets` values
    4. Model defaults
    """
    root = (project_root or _default_project_root()).resolve()
    env_map = _read_dotenv_file(env_file or (root / ".env"))
    toml_map = _read_secrets_toml(secrets_file or (root / ".streamlit" / "secrets.toml"))
    cloud_secrets = _read_st_secrets() if (secrets_file is None and environ is None) else {}
    proc_env = os.environ if environ is None else environ

    def _pick(env_key: str, section: str | None = None, toml_key: str | None = None) -> str | None:
        if env_key in proc_env and proc_env[env_key].strip():
            return proc_env[env_key]
        if env_key in env_map and env_map[env_key].strip():
            return env_map[env_key]
        for source in (toml_map, cloud_secrets):
            for k in (env_key, env_key.lower()):
                if k in source and isinstance(source[k], str) and source[k].strip():
                    return str(source[k])
            if section and toml_key:
                for sec_name in (section, section.upper(), section.lower()):
                    sec_obj = source.get(sec_name)
                    if isinstance(sec_obj, Mapping):
                        for tk in (toml_key, env_key, toml_key.upper()):
                            val = sec_obj.get(tk)
                            if isinstance(val, str) and val.strip():
                                return val
        return None

    return AppSettings(
        project_root=root,
        env=_pick("CAREERLENS_ENV") or "development",
        log_level=_pick("CAREERLENS_LOG_LEVEL") or "INFO",
        db_path=Path(_pick("CAREERLENS_DB_PATH", "storage", "db_path") or "data/careerlens.db"),
        uploads_dir=Path(_pick("CAREERLENS_UPLOADS_DIR") or "data/uploads"),
        backups_dir=Path(_pick("CAREERLENS_BACKUPS_DIR") or "backups"),
        adzuna_app_id=_clean_secret(_pick("ADZUNA_APP_ID", "adzuna", "app_id")),
        adzuna_app_key=_clean_secret(_pick("ADZUNA_APP_KEY", "adzuna", "app_key")),
        jooble_api_key=_clean_secret(_pick("JOOBLE_API_KEY", "jooble", "api_key")),
        gemini_api_key=_clean_secret(_pick("GEMINI_API_KEY", "gemini", "api_key")),
        gemini_model=_clean_model_name(
            _pick("GEMINI_MODEL", "gemini", "model")
            or _pick("CAREERLENS_GEMINI_MODEL", "gemini", "model")
        ),
        code_sandbox_url=_pick("CODE_SANDBOX_URL", "sandbox", "url") or _pick("PISTON_API_URL"),
        admin_bootstrap_username=_pick("CAREERLENS_ADMIN_BOOTSTRAP_USERNAME"),
        admin_bootstrap_email=_pick("CAREERLENS_ADMIN_BOOTSTRAP_EMAIL"),
    )
