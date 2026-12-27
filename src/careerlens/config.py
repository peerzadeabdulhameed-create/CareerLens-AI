"""Centralized application configuration and secret loading for CareerLens AI."""

from __future__ import annotations

import hashlib
import os
import re
import threading
import time
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote, urlsplit

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator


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


def _extract_scalar_str(candidate: Any) -> str | None:
    """Convert scalar env/TOML primitives into non-empty stripped strings."""
    if isinstance(candidate, bool):
        return "true" if candidate else "false"
    if isinstance(candidate, (int, float)):
        return str(candidate)
    if isinstance(candidate, str) and candidate.strip():
        return candidate.strip()
    return None


def _pick_config_value(
    env_key: str,
    section: str | None = None,
    toml_key: str | None = None,
    *,
    proc_env: Mapping[str, str],
    env_map: Mapping[str, str],
    toml_map: Mapping[str, Any],
    cloud_secrets: Mapping[str, Any],
) -> str | None:
    """Resolve one setting using exact env > .env > secrets.toml > st.secrets precedence."""
    env_raw = proc_env.get(env_key)
    if env_raw is not None and str(env_raw).strip():
        return str(env_raw)
    dotenv_raw = env_map.get(env_key)
    if dotenv_raw is not None and str(dotenv_raw).strip():
        return str(dotenv_raw)
    for source in (toml_map, cloud_secrets):
        for k in (env_key, env_key.lower()):
            if k in source:
                scalar = _extract_scalar_str(source[k])
                if scalar is not None:
                    return scalar
        if section and toml_key:
            for sec_name in (section, section.upper(), section.lower()):
                sec_obj = source.get(sec_name)
                if isinstance(sec_obj, Mapping):
                    for tk in (toml_key, env_key, toml_key.upper()):
                        if tk in sec_obj:
                            scalar = _extract_scalar_str(sec_obj.get(tk))
                            if scalar is not None:
                                return scalar
    return None


_WATCHED_CONFIG_KEYS: tuple[tuple[str, str | None, str | None], ...] = (
    ("CAREERLENS_ENV", None, None),
    ("CAREERLENS_LOG_LEVEL", None, None),
    ("ADZUNA_APP_ID", "adzuna", "app_id"),
    ("ADZUNA_APP_KEY", "adzuna", "app_key"),
    ("JOOBLE_API_KEY", "jooble", "api_key"),
    ("GEMINI_API_KEY", "gemini", "api_key"),
    ("GEMINI_MODEL", "gemini", "model"),
    ("CAREERLENS_GEMINI_MODEL", "gemini", "model"),
    ("CODE_SANDBOX_URL", "sandbox", "url"),
    ("PISTON_API_URL", "sandbox", "url"),
    ("CAREERLENS_DB_PATH", "storage", "db_path"),
    ("CAREERLENS_UPLOADS_DIR", None, None),
    ("CAREERLENS_BACKUPS_DIR", None, None),
    ("CAREERLENS_DB_BACKEND", "database", "backend"),
    ("CAREERLENS_DB_URL", "database", "url"),
    ("CAREERLENS_DB_OWNER_URL", "database", "owner_url"),
    ("CAREERLENS_DB_SSLMODE", "database", "sslmode"),
    ("CAREERLENS_DB_POOL_MIN_SIZE", "database", "pool_min_size"),
    ("CAREERLENS_DB_POOL_MAX_SIZE", "database", "pool_max_size"),
    ("CAREERLENS_DB_POOL_TIMEOUT_SECONDS", "database", "pool_timeout_seconds"),
    ("CAREERLENS_STORAGE_BACKEND", "supabase", "storage_backend"),
    ("SUPABASE_URL", "supabase", "url"),
    ("SUPABASE_SERVICE_ROLE_KEY", "supabase", "service_role_key"),
    ("SUPABASE_STORAGE_BUCKET", "supabase", "storage_bucket"),
    ("CAREERLENS_OTP_PEPPER", "email", "otp_pepper"),
    ("CAREERLENS_OTP_PEPPER", "security", "otp_pepper"),
    ("EMAIL_PROVIDER", "email", "provider"),
    ("EMAIL_FROM_ADDRESS", "email", "from_address"),
    ("EMAIL_FROM_NAME", "email", "from_name"),
    ("RESEND_API_KEY", "email", "resend_api_key"),
    ("SMTP_HOST", "email", "smtp_host"),
    ("SMTP_PORT", "email", "smtp_port"),
    ("SMTP_USERNAME", "email", "smtp_username"),
    ("SMTP_PASSWORD", "email", "smtp_password"),
    ("SMTP_USE_TLS", "email", "smtp_use_tls"),
    ("CAREERLENS_ADMIN_BOOTSTRAP_USERNAME", None, None),
    ("CAREERLENS_ADMIN_BOOTSTRAP_EMAIL", None, None),
)
_WATCHED_ENV_NAMES: tuple[str, ...] = tuple(dict.fromkeys(k for k, _, _ in _WATCHED_CONFIG_KEYS))

_SECRETS_FP_TTL_SECONDS = 30.0
_SECRETS_FP_LOCK = threading.Lock()
# Cache stores ONLY non-secret SHA-256 digests:
#   key = (resolved_root_str, file_stat_sigs, watched_env_sha256)
#   val = (monotonic_expiry, fingerprint_hex_16)
def _file_stat_sig(path: Path) -> tuple[bool, int, int]:
    """Return a lightweight (exists, mtime_ns, size) signature without reading file contents."""
    try:
        st_res = path.stat()
        return (True, int(st_res.st_mtime_ns), int(st_res.st_size))
    except OSError:
        return (False, 0, 0)


def _safe_home_secrets_path() -> Path | None:
    """Resolve user-home Streamlit secrets.toml safely without crashing stripped containers."""
    try:
        return (Path.home() / ".streamlit" / "secrets.toml").resolve()
    except (OSError, RuntimeError):
        return None


def _build_secrets_fp_cache_key(
    root: Path,
    proc_env: Mapping[str, str],
) -> tuple[str, tuple[tuple[str, bool, int, int], ...], str]:
    """Build a secret-free cache key covering root, cwd, home secrets files, and watched env."""
    candidate_paths: list[Path] = [
        root / ".env",
        root / ".streamlit" / "secrets.toml",
    ]
    try:
        cwd_toml = (Path.cwd() / ".streamlit" / "secrets.toml").resolve()
        candidate_paths.append(cwd_toml)
    except (OSError, RuntimeError):
        pass
    home_toml = _safe_home_secrets_path()
    if home_toml is not None:
        candidate_paths.append(home_toml)

    seen_paths: set[str] = set()
    stat_sigs: list[tuple[str, bool, int, int]] = []
    for path in candidate_paths:
        try:
            key_path = str(path.resolve())
        except (OSError, RuntimeError):
            key_path = str(path)
        if key_path in seen_paths:
            continue
        seen_paths.add(key_path)
        exists, mtime_ns, size = _file_stat_sig(path)
        stat_sigs.append((key_path, exists, mtime_ns, size))

    return (str(root), tuple(stat_sigs), _watched_env_digest(proc_env))


_SECRETS_FP_CACHE: dict[
    tuple[str, tuple[tuple[str, bool, int, int], ...], str],
    tuple[float, str],
] = {}


def _watched_env_digest(proc_env: Mapping[str, str]) -> str:
    """Hash watched environment entries immediately so raw secret values are never retained."""
    h = hashlib.sha256()
    for env_key in _WATCHED_ENV_NAMES:
        raw_val = proc_env.get(env_key)
        norm_val = str(raw_val).strip() if raw_val is not None else ""
        h.update(f"{env_key}={norm_val}\n".encode())
    return h.hexdigest()


def clear_secrets_fingerprint_cache() -> None:
    """Invalidate cached runtime secrets fingerprints (used in tests and explicit reloads)."""
    with _SECRETS_FP_LOCK:
        _SECRETS_FP_CACHE.clear()


def compute_runtime_secrets_fingerprint(
    project_root: Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> str:
    """Return a non-secret SHA-256 digest reflecting current credential availability/changes."""
    root = (project_root or _default_project_root()).resolve()
    use_cache = environ is None
    cache_key: tuple[str, tuple[tuple[str, bool, int, int], ...], str] | None = None

    if use_cache:
        proc_env: Mapping[str, str] = os.environ
        cache_key = _build_secrets_fp_cache_key(root, proc_env)
        now_mono = time.monotonic()
        with _SECRETS_FP_LOCK:
            cached = _SECRETS_FP_CACHE.get(cache_key)
            if cached is not None and cached[0] > now_mono:
                return cached[1]
    else:
        proc_env = environ

    env_map = _read_dotenv_file(root / ".env")
    toml_map = _read_secrets_toml(root / ".streamlit" / "secrets.toml")
    cloud_secrets = _read_st_secrets() if use_cache else {}

    h = hashlib.sha256()
    for env_key, section, toml_key in _WATCHED_CONFIG_KEYS:
        val = _pick_config_value(
            env_key,
            section,
            toml_key,
            proc_env=proc_env,
            env_map=env_map,
            toml_map=toml_map,
            cloud_secrets=cloud_secrets,
        )
        scope = f"{section}.{toml_key}" if section and toml_key else "runtime"
        norm_val = str(val).strip() if val is not None else ""
        h.update(f"{scope}:{env_key}={norm_val}\n".encode())
    digest = h.hexdigest()[:16]

    if use_cache and cache_key is not None:
        # Re-check key after reading files/secrets so concurrent changes are never cached stale.
        post_key = _build_secrets_fp_cache_key(root, proc_env)
        if post_key == cache_key:
            with _SECRETS_FP_LOCK:
                # Bound memory footprint if tests create many temporary roots.
                if len(_SECRETS_FP_CACHE) >= 32:
                    _SECRETS_FP_CACHE.clear()
                _SECRETS_FP_CACHE[cache_key] = (
                    time.monotonic() + _SECRETS_FP_TTL_SECONDS,
                    digest,
                )
    return digest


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


_BUCKET_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]$")
_MIN_OTP_PEPPER_LENGTH = 16


def _parse_bool_flag(value: Any, *, default: bool = True) -> bool:
    """Parse boolean configuration values consistently from env strings or TOML bools."""
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    norm = str(value).strip().lower()
    if norm in {"1", "true", "yes", "on"}:
        return True
    if norm in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"Invalid boolean setting value: {value!r}")


def _extract_dsn_passwords(dsn: str) -> tuple[str, ...]:
    """Extract raw and percent-decoded passwords from a PostgreSQL DSN for log scrubbing."""
    cleaned = dsn.strip()
    if not cleaned:
        return ()
    try:
        parsed = urlsplit(cleaned)
    except ValueError:
        return ()
    if not parsed.password:
        return ()
    candidates = [parsed.password]
    decoded = unquote(parsed.password)
    if decoded != parsed.password:
        candidates.append(decoded)
    return tuple(c for c in candidates if len(c) >= 4)


class AppSettings(BaseModel):
    """Validated runtime settings for CareerLens AI."""

    model_config = ConfigDict(frozen=True)

    project_root: Path = Field(default_factory=_default_project_root)
    env: Literal["development", "testing", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    db_path: Path = Path("data/careerlens.db")
    db_backend: Literal["sqlite", "postgres"] = "sqlite"
    db_url: SecretStr | None = None
    db_owner_url: SecretStr | None = None
    db_sslmode: Literal[
        "disable", "allow", "prefer", "require", "verify-ca", "verify-full"
    ] = "require"
    db_pool_min_size: int = Field(default=1, ge=1, le=10)
    db_pool_max_size: int = Field(default=5, ge=1, le=20)
    db_pool_timeout_seconds: float = Field(default=10.0, ge=1.0, le=60.0)

    raw_data_dir: Path = Path("data/raw")
    processed_data_dir: Path = Path("data/processed")
    uploads_dir: Path = Path("data/uploads")
    backups_dir: Path = Path("backups")
    logs_dir: Path = Path("logs")

    storage_backend: Literal["local", "supabase"] = "local"
    supabase_url: str | None = None
    supabase_service_role_key: SecretStr | None = None
    supabase_storage_bucket: str = "careerlens-resumes"

    email_provider: Literal["disabled", "resend", "smtp"] = "disabled"
    email_from_address: str | None = None
    email_from_name: str = "CareerLens AI"
    resend_api_key: SecretStr | None = None
    smtp_host: str | None = None
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_use_tls: bool = True
    otp_pepper: SecretStr | None = None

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

    @field_validator(
        "db_backend",
        "db_sslmode",
        "storage_backend",
        "email_provider",
        mode="before",
    )
    @classmethod
    def _normalize_lower_enum(cls, value: Any) -> str:
        return str(value).strip().lower()

    @field_validator("smtp_use_tls", mode="before")
    @classmethod
    def _normalize_smtp_tls(cls, value: Any) -> bool:
        return _parse_bool_flag(value, default=True)

    @field_validator("db_url", "db_owner_url", "otp_pepper", mode="before")
    @classmethod
    def _normalize_secret_strings(cls, value: Any) -> SecretStr | None:
        if value is None:
            return None
        raw = value.get_secret_value() if isinstance(value, SecretStr) else str(value)
        return _clean_secret(raw)

    @field_validator(
        "admin_bootstrap_username",
        "admin_bootstrap_email",
        "supabase_url",
        "email_from_address",
        "smtp_host",
        "smtp_username",
        mode="before",
    )
    @classmethod
    def _normalize_optional_str(cls, value: Any) -> str | None:
        if value is None:
            return None
        stripped = str(value).strip()
        return stripped or None

    @field_validator("supabase_storage_bucket", mode="before")
    @classmethod
    def _normalize_bucket_name(cls, value: Any) -> str:
        cleaned = str(value or "").strip() or "careerlens-resumes"
        if not _BUCKET_NAME_RE.match(cleaned):
            raise ValueError(
                "Invalid supabase_storage_bucket: must match lowercase bucket naming rules."
            )
        return cleaned

    @field_validator("email_from_name", mode="before")
    @classmethod
    def _normalize_from_name(cls, value: Any) -> str:
        cleaned = str(value or "").strip()
        return cleaned or "CareerLens AI"

    @model_validator(mode="after")
    def _validate_cross_field_settings(self) -> AppSettings:
        """Enforce consistency across database, storage, email, and production OTP settings."""
        if self.db_pool_max_size < self.db_pool_min_size:
            raise ValueError("db_pool_max_size must be greater than or equal to db_pool_min_size.")

        for label, dsn_secret in (("db_url", self.db_url), ("db_owner_url", self.db_owner_url)):
            if dsn_secret is not None:
                dsn = dsn_secret.get_secret_value().strip()
                lower_dsn = dsn.lower()
                if not (
                    lower_dsn.startswith("postgresql://") or lower_dsn.startswith("postgres://")
                ):
                    raise ValueError(
                        f"{label} must use a 'postgresql://' or 'postgres://' connection URI."
                    )

        if self.db_backend == "postgres" and self.db_url is None:
            raise ValueError("CAREERLENS_DB_URL is required when db_backend is 'postgres'.")

        if self.supabase_url is not None:
            norm_url = self.supabase_url.rstrip("/")
            if not (norm_url.lower().startswith("https://") or norm_url.lower().startswith("http://")):
                raise ValueError("supabase_url must start with 'https://' or 'http://'.")
            object.__setattr__(self, "supabase_url", norm_url)

        if self.storage_backend == "supabase" and (
            not self.supabase_url or self.supabase_service_role_key is None
        ):
            raise ValueError(
                "SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are required when "
                "storage_backend is 'supabase'."
            )

        if self.email_provider == "resend" and (
            self.resend_api_key is None or not self.email_from_address
        ):
            raise ValueError(
                "RESEND_API_KEY and EMAIL_FROM_ADDRESS are required when "
                "email_provider is 'resend'."
            )

        if self.email_provider == "smtp" and (not self.smtp_host or not self.email_from_address):
            raise ValueError(
                "SMTP_HOST and EMAIL_FROM_ADDRESS are required when email_provider is 'smtp'."
            )

        stripped_pepper = (
            self.otp_pepper.get_secret_value().strip() if self.otp_pepper is not None else ""
        )
        if self.otp_pepper is not None and len(stripped_pepper) < _MIN_OTP_PEPPER_LENGTH:
            raise ValueError(
                f"CAREERLENS_OTP_PEPPER must be at least {_MIN_OTP_PEPPER_LENGTH} characters."
            )

        if (
            self.env == "production"
            and (self.db_backend == "postgres" or self.email_provider != "disabled")
            and not stripped_pepper
        ):
            raise ValueError(
                "CAREERLENS_OTP_PEPPER is required in production when PostgreSQL or "
                "email OTP delivery is enabled."
            )

        return self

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
    def has_postgres_config(self) -> bool:
        """Return True when PostgreSQL is active and a runtime connection URI is configured."""
        return self.db_backend == "postgres" and self.db_url is not None

    @property
    def has_supabase_storage(self) -> bool:
        """Return True when private Supabase Storage REST configuration is active."""
        return (
            self.storage_backend == "supabase"
            and bool(self.supabase_url)
            and self.supabase_service_role_key is not None
        )

    @property
    def has_email_delivery(self) -> bool:
        """Return True when a transactional email provider is active and configured."""
        if self.email_provider == "resend":
            return self.resend_api_key is not None and bool(self.email_from_address)
        if self.email_provider == "smtp":
            return bool(self.smtp_host) and bool(self.email_from_address)
        return False

    @property
    def has_otp_pepper(self) -> bool:
        """Return True when CAREERLENS_OTP_PEPPER meets minimum security length."""
        return (
            self.otp_pepper is not None
            and len(self.otp_pepper.get_secret_value()) >= _MIN_OTP_PEPPER_LENGTH
        )

    def require_otp_pepper_bytes(self) -> bytes:
        """Return OTP HMAC pepper bytes, failing closed in production when unset."""
        if self.otp_pepper is not None:
            cleaned = self.otp_pepper.get_secret_value().strip()
            if len(cleaned) >= _MIN_OTP_PEPPER_LENGTH:
                return cleaned.encode("utf-8")
            if cleaned:
                raise ValueError(
                    f"CAREERLENS_OTP_PEPPER must be at least {_MIN_OTP_PEPPER_LENGTH} characters."
                )
        if self.env == "production":
            raise ValueError(
                "CAREERLENS_OTP_PEPPER must be configured in production before handling OTPs."
            )
        return b"careerlens-local-dev-otp-pepper-do-not-use-in-production"

    def redacted_database_target(self) -> str:
        """Return a credential-free description of the configured database target."""
        if self.db_backend != "postgres" or self.db_url is None:
            return f"sqlite:{self.db_path.name}"
        try:
            parsed = urlsplit(self.db_url.get_secret_value().strip())
        except ValueError:
            return "postgres:[invalid]"
        host = parsed.hostname or "unknown-host"
        port = f":{parsed.port}" if parsed.port else ""
        dbname = parsed.path or "/postgres"
        return f"postgres://{host}{port}{dbname}?sslmode={self.db_sslmode}"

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
            self.db_url,
            self.db_owner_url,
            self.supabase_service_role_key,
            self.resend_api_key,
            self.smtp_password,
            self.otp_pepper,
        ):
            if field_val is not None:
                raw = field_val.get_secret_value()
                if len(raw) >= 4:
                    values.append(raw)
        for dsn_secret in (self.db_url, self.db_owner_url):
            if dsn_secret is not None:
                for pwd in _extract_dsn_passwords(dsn_secret.get_secret_value()):
                    if pwd not in values:
                        values.append(pwd)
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
        return _pick_config_value(
            env_key,
            section,
            toml_key,
            proc_env=proc_env,
            env_map=env_map,
            toml_map=toml_map,
            cloud_secrets=cloud_secrets,
        )

    return AppSettings(
        project_root=root,
        env=_pick("CAREERLENS_ENV") or "development",
        log_level=_pick("CAREERLENS_LOG_LEVEL") or "INFO",
        db_path=Path(_pick("CAREERLENS_DB_PATH", "storage", "db_path") or "data/careerlens.db"),
        db_backend=_pick("CAREERLENS_DB_BACKEND", "database", "backend") or "sqlite",
        db_url=_clean_secret(_pick("CAREERLENS_DB_URL", "database", "url")),
        db_owner_url=_clean_secret(_pick("CAREERLENS_DB_OWNER_URL", "database", "owner_url")),
        db_sslmode=_pick("CAREERLENS_DB_SSLMODE", "database", "sslmode") or "require",
        db_pool_min_size=int(
            _pick("CAREERLENS_DB_POOL_MIN_SIZE", "database", "pool_min_size") or 1
        ),
        db_pool_max_size=int(
            _pick("CAREERLENS_DB_POOL_MAX_SIZE", "database", "pool_max_size") or 5
        ),
        db_pool_timeout_seconds=float(
            _pick("CAREERLENS_DB_POOL_TIMEOUT_SECONDS", "database", "pool_timeout_seconds") or 10.0
        ),
        uploads_dir=Path(_pick("CAREERLENS_UPLOADS_DIR") or "data/uploads"),
        backups_dir=Path(_pick("CAREERLENS_BACKUPS_DIR") or "backups"),
        storage_backend=_pick("CAREERLENS_STORAGE_BACKEND", "supabase", "storage_backend")
        or "local",
        supabase_url=_pick("SUPABASE_URL", "supabase", "url"),
        supabase_service_role_key=_clean_secret(
            _pick("SUPABASE_SERVICE_ROLE_KEY", "supabase", "service_role_key")
        ),
        supabase_storage_bucket=_pick("SUPABASE_STORAGE_BUCKET", "supabase", "storage_bucket")
        or "careerlens-resumes",
        email_provider=_pick("EMAIL_PROVIDER", "email", "provider") or "disabled",
        email_from_address=_pick("EMAIL_FROM_ADDRESS", "email", "from_address"),
        email_from_name=_pick("EMAIL_FROM_NAME", "email", "from_name") or "CareerLens AI",
        resend_api_key=_clean_secret(_pick("RESEND_API_KEY", "email", "resend_api_key")),
        smtp_host=_pick("SMTP_HOST", "email", "smtp_host"),
        smtp_port=int(_pick("SMTP_PORT", "email", "smtp_port") or 587),
        smtp_username=_pick("SMTP_USERNAME", "email", "smtp_username"),
        smtp_password=_clean_secret(_pick("SMTP_PASSWORD", "email", "smtp_password")),
        smtp_use_tls=_pick("SMTP_USE_TLS", "email", "smtp_use_tls") or "true",
        otp_pepper=_clean_secret(
            _pick("CAREERLENS_OTP_PEPPER", "email", "otp_pepper")
            or _pick("CAREERLENS_OTP_PEPPER", "security", "otp_pepper")
        ),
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
