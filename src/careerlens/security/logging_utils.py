"""Structured rotating file logging with automated secret and token redaction."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from logging.handlers import RotatingFileHandler
from pathlib import Path

from careerlens.config import AppSettings

REDACTED = "[REDACTED]"

_QUERY_SECRET_RE = re.compile(
    r"(?i)([?&](?:app_id|app_key|api_key|apikey|token|access_token|secret|password"
    r"|otp|otp_code)=)([^&\s]+)"
)
_AUTH_HEADER_RE = re.compile(
    r"(?i)(authorization\s*[:=]\s*(?:bearer|basic)\s+)([^\s,;'\"]+)"
)
_KV_SECRET_RE = re.compile(
    r"(?i)(['\"]?(?:app_id|app_key|api_key|apikey|password|passwd|secret|token|password_hash"
    r"|otp|otp_code|otp_pepper|smtp_password|resend_api_key|service_role_key"
    r"|db_url|owner_url|db_owner_url|database_url|db_password|pepper|reset_proof"
    r"|token_hash|target_email_hash|careerlens_db_url|careerlens_db_owner_url"
    r"|careerlens_otp_pepper|supabase_service_role_key)"
    r"['\"]?\s*[:=]\s*['\"]?)(?!\[REDACTED\])([^'\",\s}\]]+)(['\"]?)"
)
_DSN_PASSWORD_RE = re.compile(
    r"(?i)(postgres(?:ql)?(?:\+[a-z0-9_.-]+)?://[^:/\s@]+:)([^\s'\"]+)(@[^@/\s'\"),;]+)"
)
_JOOBLE_URL_RE = re.compile(r"(?i)(https?://[^/]*jooble\.org/api/)([^/?\s]+)")


def redact_sensitive_text(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Scrub credentials, auth headers, API query secrets, and known secret literals."""
    if not text:
        return text

    sanitized = text
    for secret in extra_secrets:
        if secret and len(secret) >= 4:
            sanitized = sanitized.replace(secret, REDACTED)

    sanitized = _DSN_PASSWORD_RE.sub(rf"\1{REDACTED}\3", sanitized)
    sanitized = _JOOBLE_URL_RE.sub(rf"\1{REDACTED}", sanitized)
    sanitized = _QUERY_SECRET_RE.sub(rf"\1{REDACTED}", sanitized)
    sanitized = _AUTH_HEADER_RE.sub(rf"\1{REDACTED}", sanitized)
    sanitized = _KV_SECRET_RE.sub(rf"\1{REDACTED}\3", sanitized)
    return sanitized


def mask_email(email: str | None) -> str:
    """Return a privacy-safe masked email address for logs and audit summaries."""
    if not email or "@" not in email:
        return "[invalid-email]"
    local, domain = email.split("@", 1)
    if len(local) <= 1:
        masked_local = "*"
    else:
        masked_local = f"{local[0]}***{local[-1]}"
    return f"{masked_local}@{domain}"


class SecretRedactingFilter(logging.Filter):
    """Logging filter that formats and redacts secrets from log messages."""

    def __init__(self, extra_secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self._secrets: tuple[str, ...] = tuple(s for s in extra_secrets if s and len(s) >= 4)

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)

        record.msg = redact_sensitive_text(rendered, self._secrets)
        record.args = ()
        if record.exc_text:
            record.exc_text = redact_sensitive_text(record.exc_text, self._secrets)
        return True


class SecretRedactingFormatter(logging.Formatter):
    """Formatter that scrubs secrets from the complete formatted line and traceback."""

    def __init__(
        self,
        fmt: str,
        datefmt: str | None = None,
        extra_secrets: Iterable[str] = (),
    ) -> None:
        super().__init__(fmt=fmt, datefmt=datefmt)
        self._secrets: tuple[str, ...] = tuple(s for s in extra_secrets if s and len(s) >= 4)

    def format(self, record: logging.LogRecord) -> str:
        formatted = super().format(record)
        return redact_sensitive_text(formatted, self._secrets)


def setup_logging(
    settings: AppSettings,
    *,
    logger_name: str = "careerlens",
    log_filename: str = "careerlens.log",
    console: bool = False,
) -> logging.Logger:
    """Configure a rotating UTF-8 file logger protected by SecretRedactingFilter."""
    settings.ensure_runtime_directories()
    log_path: Path = settings.logs_dir / log_filename

    logger = logging.getLogger(logger_name)
    logger.setLevel(getattr(logging, settings.log_level, logging.INFO))
    logger.propagate = False

    # Close and replace existing handlers cleanly so Streamlit reruns never duplicate logs
    for existing in list(logger.handlers):
        logger.removeHandler(existing)
        existing.close()

    secrets = settings.secret_values()
    formatter = SecretRedactingFormatter(
        fmt="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
        extra_secrets=secrets,
    )
    redactor = SecretRedactingFilter(secrets)

    file_handler = RotatingFileHandler(
        log_path,
        maxBytes=2_000_000,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    file_handler.addFilter(redactor)
    logger.addHandler(file_handler)

    if console:
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(formatter)
        stream_handler.addFilter(redactor)
        logger.addHandler(stream_handler)

    return logger
