"""Tests verifying Streamlit Community Cloud auto-bootstrap and secret precedence."""

from __future__ import annotations

import shutil
from pathlib import Path

from careerlens.config import load_settings
from careerlens.db.repositories import get_active_dataset_metadata, get_active_taxonomy_counts
from careerlens.db.schema import init_database
from careerlens.ui.runtime import _bootstrap_public_dataset_if_empty


def test_cloud_bootstrap_seeds_taxonomy_from_empty_db(tmp_path: Path) -> None:
    """Fresh Cloud startup initializes taxonomy automatically when active dataset is absent."""
    repo_root = Path(__file__).resolve().parents[2]
    raw_src = repo_root / "data" / "raw" / "esco_v1_2_1_ict_raw.json"
    assert raw_src.is_file()

    (tmp_path / "data" / "raw").mkdir(parents=True)
    shutil.copy2(raw_src, tmp_path / "data" / "raw" / "esco_v1_2_1_ict_raw.json")

    settings = load_settings(
        project_root=tmp_path,
        env_file=tmp_path / ".env",
        secrets_file=tmp_path / ".streamlit" / "secrets.toml",
        environ={"CAREERLENS_ENV": "production"},
    )
    settings.ensure_runtime_directories()
    init_database(settings.db_path)

    assert get_active_dataset_metadata(settings.db_path) is None
    _bootstrap_public_dataset_if_empty(settings)

    meta = get_active_dataset_metadata(settings.db_path)
    assert meta is not None
    counts = get_active_taxonomy_counts(settings.db_path)
    assert counts["categories"] == 18
    assert counts["occupations"] >= 80
    assert counts["skills"] >= 400
