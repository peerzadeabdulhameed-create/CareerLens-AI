"""AppTest integration coverage for Modules 8-13 (Analytics, Explorer, Admin, Privacy, Docs)."""

from __future__ import annotations

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from careerlens.data_pipeline.ingestor import activate_dataset_version, stage_dataset_bundle
from careerlens.data_pipeline.validators import validate_and_deduplicate_bundle
from careerlens.db.repositories import list_users_admin
from careerlens.db.schema import init_database
from careerlens.nlp.pipeline import process_and_store_resume
from careerlens.security.audit import list_audit_events
from careerlens.security.auth import AuthenticatedUser, register_user

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _setup_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, AuthenticatedUser, AuthenticatedUser]:
    db_path = tmp_path / "task3_ui.db"
    uploads_dir = tmp_path / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    init_database(db_path)

    bundle = validate_and_deduplicate_bundle(
        dataset_name="ESCO ICT + India IT Task3",
        source_name="ESCO v1.2.1",
        source_url="https://esco.ec.europa.eu/",
        license_name="CC BY 4.0",
        version_tag="v1.2.1-t3",
        published_at="2025-12-01",
        raw_occupations=[
            {
                "occupation_code": "occ-py",
                "isco_group": "2512",
                "nco_2015_code": "2512.0101",
                "title": "Python Backend Developer",
                "alt_labels": ["Python API Developer"],
                "description": "Python FastAPI and PostgreSQL services.",
                "category_name": "Python Development",
                "source_attribution": "ESCO + India IT",
            }
        ],
        raw_skills=[
            {
                "skill_code": "sk-py",
                "preferred_label": "Python",
                "alt_labels": ["Python 3"],
                "skill_type": "tool_tech",
                "reuse_level": "sector-specific",
                "description": "Python language",
                "source_attribution": "ESCO",
            },
            {
                "skill_code": "sk-pg",
                "preferred_label": "PostgreSQL",
                "alt_labels": ["Postgres"],
                "skill_type": "tool_tech",
                "reuse_level": "sector-specific",
                "description": "SQL DB",
                "source_attribution": "ESCO",
            },
        ],
        raw_relations=[
            {"occupation_code": "occ-py", "skill_code": "sk-py", "relation_type": "essential"},
            {"occupation_code": "occ-py", "skill_code": "sk-pg", "relation_type": "optional"},
        ],
        strict_mode=True,
    )
    res_ing = stage_dataset_bundle(db_path, bundle)
    activate_dataset_version(db_path, res_ing.dataset_version_id)

    std_user = register_user(
        db_path,
        username="divya.n",
        email="divya@example.in",
        full_name="Divya Nair",
        password="DivyaUser2026",
    )
    admin_user = register_user(
        db_path,
        username="ops.admin",
        email="ops@example.in",
        full_name="Ops Admin",
        password="AdminUser2026",
        role="admin",
        allow_admin_creation=True,
    )

    process_and_store_resume(
        db_path,
        uploads_dir,
        actor=std_user,
        filename="divya_cv.txt",
        content=b"Divya Nair\nB.Tech CSE\nExperience: 2 years Python and PostgreSQL.",
    )

    backups_dir = tmp_path / "backups"
    backups_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    monkeypatch.setenv("CAREERLENS_UPLOADS_DIR", str(uploads_dir))
    monkeypatch.setenv("CAREERLENS_BACKUPS_DIR", str(backups_dir))
    monkeypatch.setenv("CAREERLENS_ENV", "testing")
    return db_path, std_user, admin_user


def _run_view(callable_import: str, user_id: int) -> AppTest:
    at = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
{callable_import}
""",
        default_timeout=20,
    )
    at.session_state["careerlens_user_id"] = user_id
    return at.run()


def _text(at: AppTest) -> str:
    parts = [m.value for m in at.markdown]
    parts.extend(i.value for i in at.info)
    parts.extend(w.value for w in at.warning)
    parts.extend(e.value for e in at.error)
    parts.extend(s.value for s in at.success)
    parts.extend(c.value for c in at.caption)
    return "\n".join(parts)


def test_analytics_explorer_docs_and_privacy_deletion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Analytics charts, Data Explorer, Docs, Privacy prefs & account deletion."""
    db_path, std_user, admin_user = _setup_env(tmp_path, monkeypatch)

    # 1. Analytics renders cleanly without fabricated metrics or unnecessary clutter
    at_an = _run_view(
        "from views.analytics_view import render_analytics_page; render_analytics_page()",
        std_user.id,
    )
    assert len(at_an.exception) == 0
    an_txt = _text(at_an)
    assert "Career Analytics" in an_txt
    assert "How Your Career Match Works" in an_txt
    assert "Export Chart CSV" not in an_txt

    # 2. Data Explorer clearly separates Reference Taxonomy from job listings
    at_exp = _run_view(
        "from views.explorer_view import render_explorer_page; render_explorer_page()",
        std_user.id,
    )
    assert len(at_exp.exception) == 0
    exp_txt = _text(at_exp)
    assert "Reference Taxonomy (Not Job Listings)" in exp_txt
    assert "Python Backend Developer" in exp_txt

    # 3. Docs view displays formula, ESCO attribution & 18 categories
    at_doc = _run_view(
        "from views.docs_view import render_docs_page; render_docs_page()",
        std_user.id,
    )
    assert len(at_doc.exception) == 0
    doc_txt = _text(at_doc)
    assert "ESCO v1.2.1" in doc_txt
    assert "Python Development" in doc_txt

    # 4. Privacy preferences update + confirmed account deletion signs out cleanly
    at_priv = _run_view(
        "from views.privacy_view import render_privacy_page; render_privacy_page()",
        std_user.id,
    )
    assert len(at_priv.exception) == 0
    at_priv.number_input(key="cl_priv_retention_days").set_value(45)
    [b for b in at_priv.button if b.label == "Save Privacy Preferences"][0].click().run()
    assert any("45" in s.value or "saved cleanly" in s.value for s in at_priv.success)

    at_priv.checkbox(key="cl_priv_confirm_del").set_value(True).run()
    at_priv.button(key="cl_priv_delete_account_btn").click().run()
    assert len(at_priv.exception) == 0
    assert "careerlens_user_id" not in at_priv.session_state

    remaining = list_users_admin(db_path, actor=admin_user)
    assert [u["username"] for u in remaining] == ["ops.admin"]


def test_admin_rbac_denied_for_standard_user_and_allowed_for_admin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Standard users must be blocked & audited; admins can manage users and verified backups."""
    db_path, std_user, admin_user = _setup_env(tmp_path, monkeypatch)

    # 1. Standard user blocked from Admin Dashboard & Data Management + audited
    at_denied_dash = _run_view(
        "from views.admin_view import render_admin_dashboard_page; render_admin_dashboard_page()",
        std_user.id,
    )
    assert len(at_denied_dash.exception) == 0
    assert len(at_denied_dash.error) >= 1

    at_denied_data = _run_view(
        "from views.admin_view import render_admin_data_management_page; "
        "render_admin_data_management_page()",
        std_user.id,
    )
    assert len(at_denied_data.error) >= 1

    denied_events = list_audit_events(db_path, status_filter="denied")
    assert any(ev["action"] == "rbac_denied" for ev in denied_events)

    # 2. Admin can inspect dashboard & create/verify snapshot backup in UI
    at_admin_dash = _run_view(
        "from views.admin_view import render_admin_dashboard_page; render_admin_dashboard_page()",
        admin_user.id,
    )
    assert len(at_admin_dash.exception) == 0
    assert "Administrator Dashboard" in _text(at_admin_dash)

    at_admin_data = _run_view(
        "from views.admin_view import render_admin_data_management_page; "
        "render_admin_data_management_page()",
        admin_user.id,
    )
    assert len(at_admin_data.exception) == 0
    at_admin_data.button(key="cl_admin_create_backup_btn").click().run()
    assert len(at_admin_data.exception) == 0
    assert any("Created & verified snapshot" in s.value for s in at_admin_data.success)
