"""Unit and security edge-case tests for constants, config, and redacted logging."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
from pydantic import ValidationError

from careerlens.config import (
    AppSettings,
    clear_secrets_fingerprint_cache,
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
    PASSWORD_RESET_OTP_GLOBAL_HOURLY_LIMIT,
    PASSWORD_RESET_OTP_HOURLY_LIMIT,
    PASSWORD_RESET_OTP_LENGTH,
    PASSWORD_RESET_OTP_MAX_ATTEMPTS,
    PASSWORD_RESET_OTP_RESEND_COOLDOWN_SECONDS,
    PASSWORD_RESET_OTP_TTL_MINUTES,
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
    clear_secrets_fingerprint_cache()

    with patch("careerlens.config._read_st_secrets", return_value={}):
        fp_empty = compute_runtime_secrets_fingerprint(tmp_path)

    with patch(
        "careerlens.config._read_st_secrets",
        return_value={
            "GEMINI_API_KEY": "secret-cloud-gemini-key-123",
            "GEMINI_MODEL": "gemini-2.5-flash",
        },
    ):
        # Within the 30s TTL, in-memory st.secrets mutation hits the warm cache.
        fp_warm_hit = compute_runtime_secrets_fingerprint(tmp_path)
        assert fp_warm_hit == fp_empty
        # Explicit cache clear forces recomputation and reflects the new secret.
        clear_secrets_fingerprint_cache()
        fp_set = compute_runtime_secrets_fingerprint(tmp_path)
        settings = load_settings(project_root=tmp_path)

    assert fp_empty != fp_set
    assert "secret-cloud-gemini-key-123" not in fp_set
    assert settings.has_gemini_credentials is True
    assert settings.gemini_api_key is not None
    assert settings.gemini_api_key.get_secret_value() == "secret-cloud-gemini-key-123"
    assert settings.gemini_model == "gemini-2.5-flash"


def test_otp_and_rate_limit_constants() -> None:
    """Verify approved Forgot Password OTP & rate-limit constants."""
    assert PASSWORD_RESET_OTP_LENGTH == 6
    assert PASSWORD_RESET_OTP_TTL_MINUTES == 5
    assert PASSWORD_RESET_OTP_MAX_ATTEMPTS == 5
    assert PASSWORD_RESET_OTP_RESEND_COOLDOWN_SECONDS == 60
    assert PASSWORD_RESET_OTP_HOURLY_LIMIT == 5
    assert PASSWORD_RESET_OTP_GLOBAL_HOURLY_LIMIT == 50


def test_phase2_postgres_supabase_and_email_toml_scaffolding(tmp_path: Path) -> None:
    """Stage 1 TOML/env scaffolding loads SecretStr values safely without leaking secrets."""
    secrets_dir = tmp_path / ".streamlit"
    secrets_dir.mkdir(parents=True)
    secrets_file = secrets_dir / "secrets.toml"
    secrets_file.write_text(
        '[database]\n'
        'backend = "postgres"\n'
        'url = "postgresql://careerlens_app_user.ref:SupaSecret99!@aws-0.pooler.supabase.com:6543/postgres"\n'
        'sslmode = "require"\n'
        'pool_min_size = 2\n'
        'pool_max_size = 4\n'
        '\n'
        '[supabase]\n'
        'storage_backend = "supabase"\n'
        'url = "https://exampleproj.supabase.co/"\n'
        'service_role_key = "sb_secret_key_xyz_987"\n'
        'storage_bucket = "careerlens-resumes"\n'
        '\n'
        '[email]\n'
        'provider = "resend"\n'
        'from_address = "no-reply@careerlens.example"\n'
        'resend_api_key = "re_test_secret_12345"\n'
        'smtp_port = 465\n'
        'smtp_use_tls = false\n'
        'otp_pepper = "strong-test-pepper-at-least-16-chars"\n',
        encoding="utf-8",
    )

    settings = load_settings(
        project_root=tmp_path,
        env_file=tmp_path / ".env",
        secrets_file=secrets_file,
        environ={"CAREERLENS_ENV": "production"},
    )
    assert settings.has_postgres_config is True
    assert settings.has_supabase_storage is True
    assert settings.has_email_delivery is True
    assert settings.has_otp_pepper is True
    assert settings.db_pool_min_size == 2
    assert settings.db_pool_max_size == 4
    assert settings.supabase_url == "https://exampleproj.supabase.co"
    assert settings.smtp_port == 465
    assert settings.smtp_use_tls is False
    assert settings.require_otp_pepper_bytes() == b"strong-test-pepper-at-least-16-chars"

    redacted_target = settings.redacted_database_target()
    assert redacted_target == "postgres://aws-0.pooler.supabase.com:6543/postgres?sslmode=require"
    assert "SupaSecret99!" not in redacted_target

    serialized = f"{settings!r} {settings!s}"
    for secret_str in (
        "SupaSecret99!",
        "sb_secret_key_xyz_987",
        "re_test_secret_12345",
        "strong-test-pepper-at-least-16-chars",
    ):
        assert secret_str not in serialized
        assert secret_str in settings.secret_values()

    with secrets_file.open("rb") as fh:
        assert tomllib.load(fh)["database"]["backend"] == "postgres"


def test_phase2_production_and_cross_field_validations(tmp_path: Path) -> None:
    """Missing production OTP pepper or incomplete Postgres/Storage/Email fails loudly."""
    with pytest.raises(ValidationError, match="CAREERLENS_OTP_PEPPER"):
        load_settings(
            project_root=tmp_path,
            environ={
                "CAREERLENS_ENV": "production",
                "CAREERLENS_DB_BACKEND": "postgres",
                "CAREERLENS_DB_URL": "postgresql://u:pass1234@localhost:5432/postgres",
            },
        )

    with pytest.raises(ValidationError, match="CAREERLENS_OTP_PEPPER"):
        load_settings(
            project_root=tmp_path,
            environ={
                "CAREERLENS_ENV": "production",
                "EMAIL_PROVIDER": "resend",
                "EMAIL_FROM_ADDRESS": "no-reply@example.com",
                "RESEND_API_KEY": "re_secret_12345",
            },
        )

    with pytest.raises(ValidationError, match="at least 16 characters"):
        load_settings(
            project_root=tmp_path,
            environ={"CAREERLENS_OTP_PEPPER": "too-short"},
        )

    with pytest.raises(ValidationError, match="CAREERLENS_DB_URL"):
        AppSettings(project_root=tmp_path, db_backend="postgres")

    with pytest.raises(ValidationError, match="SUPABASE_URL"):
        AppSettings(project_root=tmp_path, storage_backend="supabase")

    with pytest.raises(ValidationError, match="RESEND_API_KEY"):
        AppSettings(
            project_root=tmp_path,
            email_provider="resend",
            email_from_address="no-reply@example.com",
        )

    with pytest.raises(ValidationError, match="SMTP_HOST"):
        AppSettings(
            project_root=tmp_path,
            email_provider="smtp",
            email_from_address="no-reply@example.com",
        )

    prod_sqlite = AppSettings(project_root=tmp_path, env="production")
    with pytest.raises(ValueError, match="CAREERLENS_OTP_PEPPER"):
        prod_sqlite.require_otp_pepper_bytes()


def test_redact_sensitive_text_scrubs_dsn_otp_and_email_secrets() -> None:
    """Redactor scrubs Postgres DSN passwords, OTP codes, peppers, and email keys."""
    raw_dsn = (
        "Connection failed for postgresql://careerlens_app:DbPassSecret99!"
        "@aws-0.pooler.supabase.com:6543/postgres"
    )
    scrubbed_dsn = redact_sensitive_text(raw_dsn)
    assert "DbPassSecret99!" not in scrubbed_dsn
    assert f"careerlens_app:{REDACTED}@aws-0.pooler.supabase.com" in scrubbed_dsn

    raw_otp = (
        "otp_code='482910' otp_pepper=pepperSecret123 resend_api_key=re_9988 "
        "smtp_password=SmtpSecret1 service_role_key=sb_srv_1122"
    )
    scrubbed_otp = redact_sensitive_text(raw_otp)
    for leaked in ("482910", "pepperSecret123", "re_9988", "SmtpSecret1", "sb_srv_1122"):
        assert leaked not in scrubbed_otp
    assert REDACTED in scrubbed_otp

    encoded_dsn = "postgres://app_user:Supa%40Pass%2399@aws-0.pooler.supabase.com:5432/postgres"
    scrubbed_encoded = redact_sensitive_text(encoded_dsn)
    assert "Supa%40Pass%2399" not in scrubbed_encoded
    assert f"app_user:{REDACTED}@aws-0.pooler.supabase.com:5432/postgres" in scrubbed_encoded

    unencoded_at_dsn = "Connect failed: 'postgresql://app_user:foo@bar@db.host:6543/postgres'"
    scrubbed_at = redact_sensitive_text(unencoded_at_dsn)
    assert "foo" not in scrubbed_at
    assert "bar" not in scrubbed_at
    assert f"app_user:{REDACTED}@db.host:6543/postgres" in scrubbed_at

    otp_query = "https://careerlens.example/auth?otp=482910&otp_code=991122&next=login"
    scrubbed_query = redact_sensitive_text(otp_query)
    assert "482910" not in scrubbed_query
    assert "991122" not in scrubbed_query
    assert f"otp={REDACTED}&otp_code={REDACTED}&next=login" in scrubbed_query

    driver_dsn = "Failed engine init postgresql+psycopg://app_user:DriverSec!9@db.host:5432/postgres"
    scrubbed_driver = redact_sensitive_text(driver_dsn)
    assert "DriverSec!9" not in scrubbed_driver
    assert f"app_user:{REDACTED}@db.host:5432/postgres" in scrubbed_driver

    env_kv = "CAREERLENS_DB_OWNER_URL=postgresql://owner:OwnPass99@h:5432/db db_owner_url=OwnTok88"
    scrubbed_env_kv = redact_sensitive_text(env_kv)
    assert "OwnPass99" not in scrubbed_env_kv
    assert "OwnTok88" not in scrubbed_env_kv


def test_otp_pepper_whitespace_and_dsn_normalization(tmp_path: Path) -> None:
    """Whitespace OTP peppers cannot bypass length checks; padded DSNs strip cleanly."""
    from pydantic import SecretStr

    with pytest.raises(ValidationError, match="CAREERLENS_OTP_PEPPER"):
        AppSettings(
            project_root=tmp_path,
            env="production",
            db_backend="postgres",
            db_url=SecretStr("  postgresql://app:Pass%4099@db.example.com:6543/postgres  "),
            otp_pepper=SecretStr(" " * 24),
        )

    with pytest.raises(ValidationError, match="at least 16 characters"):
        AppSettings(
            project_root=tmp_path,
            otp_pepper=SecretStr("   short-val   "),
        )

    with pytest.raises(ValidationError, match="CAREERLENS_DB_URL"):
        AppSettings(
            project_root=tmp_path,
            db_backend="postgres",
            db_url=SecretStr("   \t  "),
        )

    padded_settings = AppSettings(
        project_root=tmp_path,
        env="production",
        db_backend="postgres",
        db_url=SecretStr("  postgresql://app:Pass%4099@db.example.com:6543/postgres  "),
        db_owner_url=SecretStr("  postgresql://owner:OwnPass%4099@db.example.com:5432/postgres  "),
        otp_pepper=SecretStr("  valid-trimmed-pepper-16  "),
    )
    assert padded_settings.db_url is not None
    assert (
        padded_settings.db_url.get_secret_value()
        == "postgresql://app:Pass%4099@db.example.com:6543/postgres"
    )
    assert padded_settings.db_owner_url is not None
    assert (
        padded_settings.db_owner_url.get_secret_value()
        == "postgresql://owner:OwnPass%4099@db.example.com:5432/postgres"
    )
    assert padded_settings.require_otp_pepper_bytes() == b"valid-trimmed-pepper-16"
    assert (
        padded_settings.redacted_database_target()
        == "postgres://db.example.com:6543/postgres?sslmode=require"
    )
    assert "Pass%4099" in padded_settings.secret_values()
    assert "Pass@99" in padded_settings.secret_values()

    prod_ws_sqlite = AppSettings(
        project_root=tmp_path,
        env="production",
        otp_pepper=SecretStr(" " * 20),
    )
    assert prod_ws_sqlite.otp_pepper is None
    with pytest.raises(ValueError, match="CAREERLENS_OTP_PEPPER"):
        prod_ws_sqlite.require_otp_pepper_bytes()


def test_runtime_fingerprint_tracks_security_and_email_otp_pepper(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fingerprint updates when either [security].otp_pepper or [email].otp_pepper changes."""
    from unittest.mock import patch

    monkeypatch.delenv("CAREERLENS_OTP_PEPPER", raising=False)
    clear_secrets_fingerprint_cache()

    with patch("careerlens.config._read_st_secrets", return_value={}):
        fp_none = compute_runtime_secrets_fingerprint(tmp_path)

    clear_secrets_fingerprint_cache()
    with patch(
        "careerlens.config._read_st_secrets",
        return_value={"security": {"otp_pepper": "sec-pepper-value-16chars"}},
    ):
        fp_sec_1 = compute_runtime_secrets_fingerprint(tmp_path)
        sec_settings = load_settings(project_root=tmp_path)

    clear_secrets_fingerprint_cache()
    with patch(
        "careerlens.config._read_st_secrets",
        return_value={"security": {"otp_pepper": "sec-pepper-value-22chars"}},
    ):
        fp_sec_2 = compute_runtime_secrets_fingerprint(tmp_path)

    clear_secrets_fingerprint_cache()
    with patch(
        "careerlens.config._read_st_secrets",
        return_value={"email": {"otp_pepper": "email-pepper-val-16chars"}},
    ):
        fp_email = compute_runtime_secrets_fingerprint(tmp_path)
        email_settings = load_settings(project_root=tmp_path)

    assert len({fp_none, fp_sec_1, fp_sec_2, fp_email}) == 4
    assert sec_settings.require_otp_pepper_bytes() == b"sec-pepper-value-16chars"
    assert email_settings.require_otp_pepper_bytes() == b"email-pepper-val-16chars"

    clear_secrets_fingerprint_cache()
    with patch(
        "careerlens.config._read_st_secrets",
        return_value={
            "database": {"owner_url": "postgresql://owner:p1234@h:5432/db"},
            "email": {"smtp_use_tls": False},
        },
    ):
        fp_extra_1 = compute_runtime_secrets_fingerprint(tmp_path)

    clear_secrets_fingerprint_cache()
    with patch(
        "careerlens.config._read_st_secrets",
        return_value={
            "database": {"owner_url": "postgresql://owner:p1234@h:5432/db"},
            "email": {"smtp_use_tls": True},
        },
    ):
        fp_extra_2 = compute_runtime_secrets_fingerprint(tmp_path)

    assert fp_extra_1 != fp_extra_2
    assert fp_extra_1 != fp_none
