"""Smoke tests verifying the clean project scaffold and runtime imports."""

from pathlib import Path

import careerlens

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_package_version() -> None:
    """Verify the fresh careerlens package is importable with expected version."""
    assert careerlens.__version__ == "0.1.0"


def test_required_directories_exist() -> None:
    """Verify core directory layout matches Phase 1 architecture."""
    expected_dirs = [
        "assets",
        "backups",
        "data/raw",
        "data/processed",
        "data/uploads",
        "docs",
        "logs",
        "scripts",
        "src/careerlens/db",
        "src/careerlens/security",
        "src/careerlens/data_pipeline",
        "src/careerlens/nlp",
        "src/careerlens/providers",
        "src/careerlens/analytics",
        "views",
        "tests/unit",
        "tests/integration",
        "tests/security",
        "tests/e2e",
    ]
    for rel_path in expected_dirs:
        assert (PROJECT_ROOT / rel_path).is_dir(), f"Missing directory: {rel_path}"
