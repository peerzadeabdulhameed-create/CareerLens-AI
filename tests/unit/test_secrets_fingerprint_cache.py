"""Focused unit tests for hybrid caching of compute_runtime_secrets_fingerprint()."""

from __future__ import annotations

import concurrent.futures
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "src"))

from careerlens import config as cfg_mod


@pytest.fixture(autouse=True)
def _clean_fp_cache() -> None:
    cfg_mod.clear_secrets_fingerprint_cache()
    yield
    cfg_mod.clear_secrets_fingerprint_cache()


def test_secrets_fp_cache_hits_and_avoids_repeated_st_secrets_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CAREERLENS_ENV", "testing")
    with patch.object(cfg_mod, "_read_st_secrets", return_value={"gemini": {"api_key": "k1"}}) as spy:
        fp1 = cfg_mod.compute_runtime_secrets_fingerprint(project_root=tmp_path)
        fp2 = cfg_mod.compute_runtime_secrets_fingerprint(project_root=tmp_path)
        assert fp1 == fp2
        assert len(fp1) == 16
        assert spy.call_count == 1


def test_secrets_fp_invalidates_immediately_on_env_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GEMINI_MODEL", "gemini-2.5-flash")
    with patch.object(cfg_mod, "_read_st_secrets", return_value={}) as spy:
        fp1 = cfg_mod.compute_runtime_secrets_fingerprint(project_root=tmp_path)
        monkeypatch.setenv("GEMINI_MODEL", "gemini-2.5-pro")
        fp2 = cfg_mod.compute_runtime_secrets_fingerprint(project_root=tmp_path)
        assert fp1 != fp2
        assert spy.call_count == 2


def test_secrets_fp_invalidates_immediately_on_dotenv_and_toml_changes(
    tmp_path: Path,
) -> None:
    env_file = tmp_path / ".env"
    toml_dir = tmp_path / ".streamlit"
    toml_dir.mkdir()
    toml_file = toml_dir / "secrets.toml"

    with patch.object(cfg_mod, "_read_st_secrets", return_value={}) as spy:
        fp0 = cfg_mod.compute_runtime_secrets_fingerprint(project_root=tmp_path)
        env_file.write_text("GEMINI_API_KEY=alpha_test_val_1\n", encoding="utf-8")
        fp1 = cfg_mod.compute_runtime_secrets_fingerprint(project_root=tmp_path)
        assert fp1 != fp0

        # Force distinct mtime_ns even on coarse filesystem timestamps
        env_file.write_text("GEMINI_API_KEY=alpha_test_val_22\n", encoding="utf-8")
        st = env_file.stat()
        os.utime(env_file, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))
        fp2 = cfg_mod.compute_runtime_secrets_fingerprint(project_root=tmp_path)
        assert fp2 != fp1

        toml_file.write_text('[gemini]\nmodel = "gemini-2.5-pro"\n', encoding="utf-8")
        fp3 = cfg_mod.compute_runtime_secrets_fingerprint(project_root=tmp_path)
        assert fp3 != fp2
        assert spy.call_count == 4


def test_secrets_fp_ttl_expiry_detects_in_memory_st_secrets_change(
    tmp_path: Path,
) -> None:
    fake_now = [100.0]
    secret_box = [{"gemini": {"api_key": "mem_val_one"}}]

    def _mock_mono() -> float:
        return fake_now[0]

    def _mock_st_secrets() -> dict:
        return secret_box[0]

    with (
        patch.object(cfg_mod.time, "monotonic", side_effect=_mock_mono),
        patch.object(cfg_mod, "_read_st_secrets", side_effect=_mock_st_secrets) as spy,
    ):
        fp1 = cfg_mod.compute_runtime_secrets_fingerprint(project_root=tmp_path)
        secret_box[0] = {"gemini": {"api_key": "mem_val_two"}}
        # Still inside 30s TTL -> cached hit
        fake_now[0] = 120.0
        fp2 = cfg_mod.compute_runtime_secrets_fingerprint(project_root=tmp_path)
        assert fp2 == fp1
        assert spy.call_count == 1
        # Past 30s TTL -> recomputes and detects new in-memory st.secrets value
        fake_now[0] = 131.0
        fp3 = cfg_mod.compute_runtime_secrets_fingerprint(project_root=tmp_path)
        assert fp3 != fp1
        assert spy.call_count == 2


def test_secrets_fp_explicit_environ_bypasses_cache_deterministically(
    tmp_path: Path,
) -> None:
    with patch.object(cfg_mod, "_read_st_secrets", return_value={"gemini": {"api_key": "ignored"}}) as spy:
        fp1 = cfg_mod.compute_runtime_secrets_fingerprint(
            project_root=tmp_path, environ={"GEMINI_MODEL": "m1"}
        )
        fp2 = cfg_mod.compute_runtime_secrets_fingerprint(
            project_root=tmp_path, environ={"GEMINI_MODEL": "m2"}
        )
        fp1_again = cfg_mod.compute_runtime_secrets_fingerprint(
            project_root=tmp_path, environ={"GEMINI_MODEL": "m1"}
        )
        assert fp1 == fp1_again
        assert fp1 != fp2
        assert spy.call_count == 0
        assert cfg_mod._SECRETS_FP_CACHE == {}


def test_secrets_fp_cache_stores_zero_raw_secrets_and_is_thread_safe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sentinel_secret = "SUPER_SECRET_SENTINEL_XYZ_987654"
    monkeypatch.setenv("GEMINI_API_KEY", sentinel_secret)
    monkeypatch.setenv("RESEND_API_KEY", "RESEND_SENTINEL_ABC_123456")

    def _call(_: int) -> str:
        return cfg_mod.compute_runtime_secrets_fingerprint(project_root=tmp_path)

    with patch.object(cfg_mod, "_read_st_secrets", return_value={}):
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(_call, range(24)))

    assert len(set(results)) == 1
    serialized_cache = repr(cfg_mod._SECRETS_FP_CACHE)
    assert sentinel_secret not in serialized_cache
    assert "RESEND_SENTINEL_ABC_123456" not in serialized_cache
    # Value must strictly be the 16-char hex digest
    for _, val in cfg_mod._SECRETS_FP_CACHE.values():
        assert len(val) == 16
        assert all(c in "0123456789abcdef" for c in val)


def test_secrets_fp_clear_forces_recompute(tmp_path: Path) -> None:
    with patch.object(cfg_mod, "_read_st_secrets", return_value={}) as spy:
        cfg_mod.compute_runtime_secrets_fingerprint(project_root=tmp_path)
        cfg_mod.compute_runtime_secrets_fingerprint(project_root=tmp_path)
        assert spy.call_count == 1
        cfg_mod.clear_secrets_fingerprint_cache()
        cfg_mod.compute_runtime_secrets_fingerprint(project_root=tmp_path)
        assert spy.call_count == 2


def test_secrets_fp_survives_path_home_runtime_error(tmp_path: Path) -> None:
    with (
        patch.object(cfg_mod.Path, "home", side_effect=RuntimeError("no home dir")),
        patch.object(cfg_mod, "_read_st_secrets", return_value={}) as spy,
    ):
        fp1 = cfg_mod.compute_runtime_secrets_fingerprint(project_root=tmp_path)
        fp2 = cfg_mod.compute_runtime_secrets_fingerprint(project_root=tmp_path)
        assert len(fp1) == 16
        assert fp1 == fp2
        assert spy.call_count == 1


def test_secrets_fp_tracks_cwd_secrets_toml_and_deduplicates_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj_dir = tmp_path / "proj"
    cwd_dir = tmp_path / "cwd"
    proj_dir.mkdir()
    (cwd_dir / ".streamlit").mkdir(parents=True)
    cwd_toml = cwd_dir / ".streamlit" / "secrets.toml"

    # Distinct cwd != project_root -> cwd secrets.toml included and invalidates immediately
    monkeypatch.chdir(cwd_dir)
    with patch.object(cfg_mod, "_read_st_secrets", return_value={}) as spy:
        cfg_mod.compute_runtime_secrets_fingerprint(project_root=proj_dir)
        cwd_toml.write_text('[gemini]\nmodel = "gemini-2.5-pro"\n', encoding="utf-8")
        cfg_mod.compute_runtime_secrets_fingerprint(project_root=proj_dir)
        assert spy.call_count == 2

    # Identical cwd == project_root -> no duplicate stat entry for secrets.toml
    key = cfg_mod._build_secrets_fp_cache_key(cwd_dir.resolve(), os.environ)
    tracked_paths = [entry[0] for entry in key[1]]
    assert len(tracked_paths) == len(set(tracked_paths))


def test_secrets_fp_skips_caching_when_config_changes_mid_computation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GEMINI_MODEL", "gemini-2.5-flash")

    def _mutate_during_read() -> dict:
        monkeypatch.setenv("GEMINI_MODEL", "gemini-2.5-pro")
        return {}

    with patch.object(cfg_mod, "_read_st_secrets", side_effect=_mutate_during_read):
        cfg_mod.compute_runtime_secrets_fingerprint(project_root=tmp_path)

    # Because GEMINI_MODEL changed mid-read, result must NOT be cached under stale pre-read key.
    assert cfg_mod._SECRETS_FP_CACHE == {}
