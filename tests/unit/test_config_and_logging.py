"""Unit and security edge-case tests for constants, config, and redacted logging."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
from pydantic import ValidationError

from careerlens.config import (
    AppSettings,
    compute_runtime_secrets_fingerprint,
    load_settings,
)
from careerlens.constants import (
    ALLOWED_ISCO_PREFIXES,
    ALLOWED_RESUME_EXTENSIONS,
    IT_CATEGORIES,
    IT_CATEGORY_BY_NAME,
    IT_CATEGORY_BY_SLUG,
    IT_CATEGORY_NAMES,
    MAX_RESUME_SIZE_BYTES,
    MIN_PASSWORD_LENGTH,
    PDF_MAGIC_BYTES,
)
from careerlens.security.logging_utils import (
    REDACTED,
    mask_email,
    redact_sensitive_text,
    setup_logging,
)


def test_it_categories_strict_eighteen() -> None:
    """Verify exact 18 India IT categories with unique slugs, names, and order."""
    expected_names = {
        "Software Development",
        "Python Development",
        "Java Development",
        "Web Development",
        "Full Stack Development",
        "Frontend Development",
        "Backend Development",
        "Data Analytics",
        "Data Science",
        "Artificial Intelligence",
        "Machine Learning",
        "Cloud Computing",
        "DevOps",
        "Cybersecurity",
        "Database Administration",
        "Networking",
        "Software Testing and QA",
        "UI/UX Design",
    }
    assert len(IT_CATEGORIES) == 18
    assert set(IT_CATEGORY_NAMES) == expected_names
    assert len(IT_CATEGORY_BY_SLUG) == 18
    assert len(IT_CATEGORY_BY_NAME) == 18
    assert [c.display_order for c in IT_CATEGORIES] == list(range(1, 19))


def test_security_and_isco_constants() -> None:
    """Verify ISCO ICT prefixes and upload/password policy constants."""
    assert ALLOWED_ISCO_PREFIXES == ("133", "25", "35")
    assert ALLOWED_RESUME_EXTENSIONS == frozenset({".pdf", ".txt"})
    assert MAX_RESUME_SIZE_BYTES == 5 * 1024 * 1024
    assert PDF_MAGIC_BYTES == b"%PDF-"
    assert MIN_PASSWORD_LENGTH >= 8


def test_load_settings_defaults_without_credentials(tmp_path: Path) -> None:
    """Offline defaults have no fake API credentials and expose only zero-auth feeds."""
    settings = load_settings(
        project_root=tmp_path,
        env_file=tmp_path / ".env",
        secrets_file=tmp_path / ".streamlit" / "secrets.toml",
        environ={},
    )
    assert settings.project_root == tmp_path.resolve()
    assert settings.db_path == (tmp_path / "data" / "careerlens.db").resolve()
    assert settings.has_adzuna_credentials is False
    assert settings.has_jooble_credentials is False
    assert settings.configured_job_providers == ("jobsforce", "remotive")
    assert settings.secret_values() == ()


def test_load_settings_precedence_and_secret_masking(tmp_path: Path) -> None:
    """Env vars override .env which overrides secrets.toml; secrets stay masked in repr."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "CAREERLENS_ENV=testing\n"
        "ADZUNA_APP_ID=env-app-id\n"
        "ADZUNA_APP_KEY=env-app-key-secret\n",
        encoding="utf-8",
    )

    secrets_dir = tmp_path / ".streamlit"
    secrets_dir.mkdir(parents=True)
    secrets_file = secrets_dir / "secrets.toml"
    secrets_file.write_text(
        '[adzuna]\napp_id = "toml-id"\napp_key = "toml-key"\n'
        '[jooble]\napi_key = "toml-jooble-secret"\n',
        encoding="utf-8",
    )

    settings = load_settings(
        project_root=tmp_path,
        env_file=env_file,
        secrets_file=secrets_file,
        environ={"ADZUNA_APP_ID": "os-override-id", "CAREERLENS_LOG_LEVEL": "debug"},
    )

    assert settings.env == "testing"
    assert settings.log_level == "DEBUG"
    assert settings.has_adzuna_credentials is True
    assert settings.has_jooble_credentials is True
    assert settings.configured_job_providers == ("adzuna", "jooble", "jobsforce", "remotive")
    assert settings.adzuna_app_id is not None
    assert settings.adzuna_app_id.get_secret_value() == "os-override-id"
    assert settings.adzuna_app_key is not None
    assert settings.adzuna_app_key.get_secret_value() == "env-app-key-secret"
    assert settings.jooble_api_key is not None
    assert settings.jooble_api_key.get_secret_value() == "toml-jooble-secret"

    serialized = f"{settings!r} {settings!s}"
    assert "env-app-key-secret" not in serialized
    assert "toml-jooble-secret" not in serialized
    assert "os-override-id" not in serialized


def test_load_settings_treats_whitespace_secrets_as_unset(tmp_path: Path) -> None:
    """Whitespace-only credentials must not pass as configured credentials."""
    settings = load_settings(
        project_root=tmp_path,
        environ={"ADZUNA_APP_ID": "   ", "ADZUNA_APP_KEY": "\t", "JOOBLE_API_KEY": ""},
    )
    assert settings.has_adzuna_credentials is False
    assert settings.has_jooble_credentials is False


def test_settings_rejects_invalid_values_loudly(tmp_path: Path) -> None:
    """Invalid log levels, envs, timeouts, or malformed TOML must fail explicitly."""
    with pytest.raises(ValidationError):
        AppSettings(project_root=tmp_path, log_level="VERBOSE")

    with pytest.raises(ValidationError):
        AppSettings(project_root=tmp_path, env="staging")

    with pytest.raises(ValidationError):
        AppSettings(project_root=tmp_path, http_timeout_seconds=0.1)

    bad_toml = tmp_path / "bad.toml"
    bad_toml.write_text("[adzuna\napp_id = 'unclosed", encoding="utf-8")
    with pytest.raises(tomllib.TOMLDecodeError):
        load_settings(project_root=tmp_path, secrets_file=bad_toml, environ={})


def test_ensure_runtime_directories_creates_expected_paths(tmp_path: Path) -> None:
    """Runtime directory setup creates uploads, backups, logs, and DB parent folder."""
    settings = load_settings(project_root=tmp_path, environ={})
    settings.ensure_runtime_directories()
    for path in (
        settings.db_path.parent,
        settings.raw_data_dir,
        settings.processed_data_dir,
        settings.uploads_dir,
        settings.backups_dir,
        settings.logs_dir,
    ):
        assert path.is_dir()


def test_redact_sensitive_text_patterns() -> None:
    """Redactor scrubs query keys, Jooble paths, auth headers, dicts, and literals."""
    assert redact_sensitive_text("") == ""

    raw_url = (
        "GET https://api.adzuna.com/v1/api/jobs/in/search/1"
        "?app_id=myId123&app_key=superSecretKey99&what=python"
    )
    scrubbed_url = redact_sensitive_text(raw_url)
    assert "myId123" not in scrubbed_url
    assert "superSecretKey99" not in scrubbed_url
    assert "what=python" in scrubbed_url
    assert REDACTED in scrubbed_url

    jooble_msg = "POST https://in.jooble.org/api/abc-123-secret-key failed 500"
    scrubbed_jooble = redact_sensitive_text(jooble_msg)
    assert "abc-123-secret-key" not in scrubbed_jooble
    assert f"jooble.org/api/{REDACTED}" in scrubbed_jooble

    header_msg = "Authorization: Bearer tok_live_987654 and password='MyPassword!1'"
    scrubbed_header = redact_sensitive_text(header_msg)
    assert "tok_live_987654" not in scrubbed_header
    assert "MyPassword!1" not in scrubbed_header

    literal_msg = "Failed using raw token val_xyz_9988"
    assert "val_xyz_9988" not in redact_sensitive_text(literal_msg, extra_secrets=("val_xyz_9988",))


def test_mask_email_behavior() -> None:
    """Emails are masked safely and malformed emails do not crash."""
    assert mask_email("student@example.com") == "s***t@example.com"
    assert mask_email("a@example.com") == "*@example.com"
    assert mask_email(None) == "[invalid-email]"
    assert mask_email("not-an-email") == "[invalid-email]"


def test_setup_logging_redacts_messages_and_tracebacks_without_duplicate_handlers(
    tmp_path: Path,
) -> None:
    """Logger prevents duplicate handlers, survives % chars, and scrubs tracebacks."""
    settings = load_settings(
        project_root=tmp_path,
        environ={"ADZUNA_APP_ID": "id_9988", "ADZUNA_APP_KEY": "secret_key_7766"},
    )
    logger_name = f"careerlens.test.{tmp_path.name}"
    logger1 = setup_logging(settings, logger_name=logger_name, log_filename="test.log")
    logger2 = setup_logging(settings, logger_name=logger_name, log_filename="test.log")
    assert logger1 is logger2
    assert len(logger2.handlers) == 1

    logger2.info("Coverage is 100%% for url https://api.adzuna.com?app_key=%s", "secret_key_7766")
    try:
        raise RuntimeError("Upstream error for key=secret_key_7766 and token=tok_abc_123")
    except RuntimeError:
        logger2.exception("Request failed during sync")

    for handler in list(logger2.handlers):
        handler.flush()
        logger2.removeHandler(handler)
        handler.close()

    log_content = (settings.logs_dir / "test.log").read_text(encoding="utf-8")
    assert "Coverage is 100%" in log_content
    assert "secret_key_7766" not in log_content
    assert "tok_abc_123" not in log_content
    assert REDACTED in log_content


def test_st_secrets_gemini_loading_and_fingerprint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Top-level st.secrets['GEMINI_API_KEY'] loads cleanly and fingerprint tracks updates."""
    from unittest.mock import patch

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)

    with patch("careerlens.config._read_st_secrets", return_value={}):
        fp_empty = compute_runtime_secrets_fingerprint(tmp_path)

    with patch(
        "careerlens.config._read_st_secrets",
        return_value={
            "GEMINI_API_KEY": "secret-cloud-gemini-key-123",
            "GEMINI_MODEL": "gemini-2.5-flash",
        },
    ):
        fp_set = compute_runtime_secrets_fingerprint(tmp_path)
        settings = load_settings(project_root=tmp_path)

    assert fp_empty != fp_set
    assert "secret-cloud-gemini-key-123" not in fp_set
    assert settings.has_gemini_credentials is True
    assert settings.gemini_api_key is not None
    assert settings.gemini_api_key.get_secret_value() == "secret-cloud-gemini-key-123"
    assert settings.gemini_model == "gemini-2.5-flash"
