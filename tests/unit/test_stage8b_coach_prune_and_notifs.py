"""Stage 8-B tests: Coach batching + lazy vacancies, prune TTL guard & same-rerun notification reuse."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

import careerlens.db.connection as db_conn
import careerlens.db.repositories as repos
import careerlens.providers.manager as mgr_mod
import careerlens.ui.runtime as rt_mod
from careerlens.config import load_settings
from careerlens.data_pipeline.ingestor import ensure_active_dataset_loaded
from careerlens.db.schema import init_database
from careerlens.nlp.pipeline import process_and_store_resume
from careerlens.providers.manager import (
    invalidate_prune_ttl_cache,
    prune_expired_vacancies,
)
from careerlens.security.auth import AuthorizationError, register_user

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _seed(tmp_path: Path) -> tuple[Path, Any, Any, Any, Any]:
    db_path = tmp_path / "s8b.db"
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    init_database(db_path)
    settings = load_settings(
        project_root=PROJECT_ROOT,
        environ={
            "CAREERLENS_DB_PATH": str(db_path),
            "CAREERLENS_ENV": "testing",
            "CAREERLENS_UPLOADS_DIR": str(uploads),
        },
    )
    ensure_active_dataset_loaded(db_path, processed_dir=settings.processed_data_dir)
    alice = register_user(
        db_path,
        username="s8b_alice",
        full_name="Alice EightB",
        email="alice8b@example.in",
        password="StrongPassword!123",
    )
    bob = register_user(
        db_path,
        username="s8b_bob",
        full_name="Bob EightB",
        email="bob8b@example.in",
        password="StrongPassword!123",
    )
    admin = register_user(
        db_path,
        username="s8b_admin",
        full_name="Admin EightB",
        email="admin8b@example.in",
        password="StrongPassword!123",
    )
    conn = sqlite3.connect(db_path)
    conn.execute(
        "UPDATE users SET role = 'admin', approval_status = 'approved' WHERE id = ?;",
        (admin.id,),
    )
    conn.commit()
    conn.close()
    admin = admin.model_copy(update={"role": "admin", "approval_status": "approved"})

    process_and_store_resume(
        db_path,
        uploads,
        actor=alice,
        filename="alice.txt",
        content=b"Alice EightB\nSkills: Python, SQL, FastAPI, Docker\nEducation: B.Tech CSE 2027\n",
    )
    repos.append_ai_coach_message(
        db_path,
        actor=alice,
        target_user_id=alice.id,
        role="user",
        provider_name="user",
        message_text="First question",
        conversation_id="conv-a",
        conversation_title="Alice Thread A",
    )
    repos.append_ai_coach_message(
        db_path,
        actor=alice,
        target_user_id=alice.id,
        role="assistant",
        provider_name="gemini",
        message_text="First answer",
        conversation_id="conv-a",
        conversation_title="Alice Thread A",
    )
    repos.append_ai_coach_message(
        db_path,
        actor=bob,
        target_user_id=bob.id,
        role="user",
        provider_name="user",
        message_text="Bob secret question",
        conversation_id="conv-bob",
        conversation_title="Bob Secret Thread",
    )
    repos.sync_user_notifications(
        db_path,
        actor=alice,
        target_user_id=alice.id,
        notifications=[
            {
                "notif_key": "s8b-n1",
                "severity": "info",
                "title": "Alice Alert",
                "message": "Check your roadmap.",
            }
        ],
    )
    repos.sync_user_notifications(
        db_path,
        actor=bob,
        target_user_id=bob.id,
        notifications=[
            {
                "notif_key": "s8b-b1",
                "severity": "info",
                "title": "Bob Alert",
                "message": "Bob only message.",
            }
        ],
    )
    return db_path, settings, alice, bob, admin


def test_workspace_bundle_coach_batching_parity_idor_and_admin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Coach conversations + messages match standalone outputs in 1 RO tx, enforce IDOR & admin."""
    db_path, _settings, alice, bob, admin = _seed(tmp_path)

    exp_convs = repos.list_ai_coach_conversations(db_path, actor=alice, target_user_id=alice.id)
    exp_msgs = repos.list_ai_coach_messages(
        db_path, actor=alice, target_user_id=alice.id, conversation_id="conv-a"
    )
    assert len(exp_convs) == 1
    assert len(exp_msgs) == 2

    # Defaults stay False and empty
    default_b = repos.load_user_workspace_bundle(db_path, actor=alice, target_user_id=alice.id)
    assert default_b["coach_conversations"] == []
    assert default_b["coach_messages"] == []
    assert default_b["selected_coach_conversation_id"] is None

    # One read-only transaction loads both conversations and messages
    tx_calls = 0
    orig_tx = repos.transaction

    @contextmanager
    def _spy_tx(target: Any, *, read_only: bool = False, context: Any = None, **kw: Any):
        nonlocal tx_calls
        tx_calls += 1
        assert read_only is True
        with orig_tx(target, read_only=read_only, context=context, **kw) as c:
            yield c

    monkeypatch.setattr(repos, "transaction", _spy_tx)
    bundle = repos.load_user_workspace_bundle(
        db_path,
        actor=alice,
        target_user_id=alice.id,
        include_coach_conversations=True,
        include_coach_messages=True,
    )
    assert tx_calls == 1
    assert bundle["selected_coach_conversation_id"] == "conv-a"
    assert bundle["coach_conversations"] == exp_convs
    assert bundle["coach_messages"] == exp_msgs

    # Asking for Bob's conversation_id under Alice's scope returns empty (strict user_id filter)
    foreign_conv = repos.load_user_workspace_bundle(
        db_path,
        actor=alice,
        target_user_id=alice.id,
        include_coach_conversations=True,
        include_coach_messages=True,
        coach_conversation_id="conv-bob",
    )
    assert foreign_conv["coach_messages"] == []

    # Admin parity
    admin_b = repos.load_user_workspace_bundle(
        db_path,
        actor=admin,
        target_user_id=alice.id,
        include_coach_conversations=True,
        include_coach_messages=True,
    )
    assert admin_b["coach_conversations"] == exp_convs
    assert admin_b["coach_messages"] == exp_msgs

    # Bob denied Alice's coach data before opening any DB tx
    tx_calls = 0
    with pytest.raises(AuthorizationError):
        repos.load_user_workspace_bundle(
            db_path,
            actor=bob,
            target_user_id=alice.id,
            include_coach_conversations=True,
            include_coach_messages=True,
        )
    assert tx_calls == 0


def test_coach_view_lazy_vacancies_single_bundle_and_direct_helper_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Coach render skips list_cached_vacancies & separate thread queries; direct helper keeps fallback."""
    import views.coach_view as cv_mod

    db_path, settings, alice, _bob, _admin = _seed(tmp_path)
    monkeypatch.setattr(cv_mod, "get_runtime_settings", lambda: settings)

    monkeypatch.setattr(
        cv_mod,
        "list_ai_coach_conversations",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must use workspace bundle")),
    )
    monkeypatch.setattr(
        cv_mod,
        "list_ai_coach_messages",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must use workspace bundle")),
    )
    vac_calls = 0

    def _spy_vac(*args: Any, **kwargs: Any):
        nonlocal vac_calls
        vac_calls += 1
        return []

    monkeypatch.setattr(cv_mod, "list_cached_vacancies", _spy_vac)

    at = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.coach_view import render_coach_page
render_coach_page()
""",
        default_timeout=25,
    )
    at.session_state["careerlens_user_id"] = alice.id
    at.run()
    assert len(at.exception) == 0
    assert vac_calls == 0
    all_md = "\n".join(str(m.value) for m in at.markdown)
    assert "First question" in all_md
    assert "First answer" in all_md

    # Direct _build_workspace_context() call still queries vacancies by default
    ctx = cv_mod._build_workspace_context(db_path, alice)
    assert vac_calls == 1
    assert "matching_active_vacancies" in ctx


def test_prune_expired_vacancies_ttl_force_db_isolation_and_failure_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prune TTL skips repeat RW tx per DB target, honors force=True, and retries after error."""
    invalidate_prune_ttl_cache()
    db1 = tmp_path / "p1.db"
    db2 = tmp_path / "p2.db"
    for p in (db1, db2):
        init_database(p)

    now = datetime.now(UTC)
    past = (now - timedelta(days=2)).isoformat()
    fetched = (now - timedelta(days=5)).isoformat()
    conn = sqlite3.connect(db1)
    conn.execute(
        """
        INSERT INTO job_vacancies (
            provider_name, external_job_id, title, company_name, location_raw,
            city, is_remote, employment_type, work_mode, redirect_url,
            description_snippet, compensation_status, safety_status, fee_status,
            availability_status, dedup_hash, raw_payload_hash, fetched_at, expires_at, is_active
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1);
        """,
        (
            "greenhouse", "exp-1", "Old Role", "Acme", "Bengaluru, India",
            "Bengaluru", 0, "full-time", "onsite", "https://example.com/exp",
            "Expired listing", "not_disclosed", "verified_official", "confirmed_no_fee",
            "active", "exp-hash-1", "raw-exp-1", fetched, past,
        ),
    )
    conn.commit()
    conn.close()

    tx_calls: list[Path] = []
    orig_tx = mgr_mod.transaction

    @contextmanager
    def _spy_tx(target: Any, *args: Any, **kwargs: Any):
        tx_calls.append(Path(target))
        with orig_tx(target, *args, **kwargs) as c:
            yield c

    monkeypatch.setattr(mgr_mod, "transaction", _spy_tx)

    # First call executes and prunes 1 expired row
    assert prune_expired_vacancies(db1) == 1
    assert len(tx_calls) == 1

    # Second call within TTL skips DB transaction entirely
    assert prune_expired_vacancies(db1) == 0
    assert len(tx_calls) == 1

    # Different DB target is tracked independently
    assert prune_expired_vacancies(db2) == 0
    assert len(tx_calls) == 2

    # Explicit force=True bypasses TTL
    assert prune_expired_vacancies(db1, force=True) == 0
    assert len(tx_calls) == 3

    # Failed prune must NOT record TTL timestamp; subsequent call retries
    invalidate_prune_ttl_cache(db1)
    fail_once = {"flag": True}

    @contextmanager
    def _failing_tx(target: Any, *args: Any, **kwargs: Any):
        tx_calls.append(Path(target))
        if fail_once["flag"]:
            fail_once["flag"] = False
            raise RuntimeError("transient DB error")
        with orig_tx(target, *args, **kwargs) as c:
            yield c

    monkeypatch.setattr(mgr_mod, "transaction", _failing_tx)
    with pytest.raises(RuntimeError, match="transient DB error"):
        prune_expired_vacancies(db1)
    assert len(tx_calls) == 4
    # Next normal call retries immediately (not suppressed by TTL)
    assert prune_expired_vacancies(db1) == 0
    assert len(tx_calls) == 5

    invalidate_prune_ttl_cache()


def test_same_rerun_notification_reuse_isolation_reset_and_mark_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ContextVar notifications stay strictly per-rerun and per-user; mark-read clears & reruns."""
    db_path, settings, alice, bob, _admin = _seed(tmp_path)

    # Outside scope: returns None (never persists globally)
    rt_mod.set_request_scoped_notifications(db_path, alice, [{"id": 1, "title": "Leak", "is_read": False}])
    assert rt_mod.get_request_scoped_notifications(db_path, alice) is None

    # Inside scope: exact user gets data; other user gets None; resets on exit
    with rt_mod.begin_auth_request_scope():
        rt_mod.set_request_scoped_notifications(
            db_path, alice, [{"id": 1, "title": "Alice Only", "is_read": False}]
        )
        assert rt_mod.get_request_scoped_notifications(db_path, alice) == [
            {"id": 1, "title": "Alice Only", "is_read": False}
        ]
        assert rt_mod.get_request_scoped_notifications(db_path, bob) is None
        rt_mod.clear_request_scoped_notifications()
        assert rt_mod.get_request_scoped_notifications(db_path, alice) is None

    with rt_mod.begin_auth_request_scope():
        rt_mod.set_request_scoped_notifications(
            db_path, alice, [{"id": 1, "title": "Temp", "is_read": False}]
        )
    # Automatically reset after scope exit
    with rt_mod.begin_auth_request_scope():
        assert rt_mod.get_request_scoped_notifications(db_path, alice) is None

    # Full Settings -> populate_topbar_notifications reuse: 0 extra list_user_notifications calls
    import views.privacy_view as pv_mod

    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    monkeypatch.setenv("CAREERLENS_ENV", "testing")
    monkeypatch.setattr(pv_mod, "get_runtime_settings", lambda: settings)
    notif_db_calls = 0
    orig_list_notifs = repos.list_user_notifications

    def _spy_list_notifs(*args: Any, **kwargs: Any):
        nonlocal notif_db_calls
        notif_db_calls += 1
        return orig_list_notifs(*args, **kwargs)

    monkeypatch.setattr(repos, "list_user_notifications", _spy_list_notifs)

    at = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from datetime import UTC, datetime
import streamlit as st
st.session_state.setdefault("careerlens_user_id", {alice.id})
st.session_state.setdefault("careerlens_last_activity_ts", "{datetime.now(UTC).isoformat()}")
import app as a
with a.begin_auth_request_scope():
    st_s = a.get_runtime_settings()
    db_t = a.get_db_target(st_s)
    us = a.get_current_user(db_t)
    assert us is not None
    bs = a.render_workspace_topbar(st_s, us, defer_user_notifications=True)
    from views.privacy_view import render_settings_privacy_page
    render_settings_privacy_page()
    a.populate_topbar_notifications(bs, st_s, us)
""",
        default_timeout=25,
    )
    at.run()
    assert len(at.exception) == 0
    assert notif_db_calls == 0
    assert "Alice Alert" in "\n".join(str(m.value) for m in at.markdown)

    # Clicking Mark Read persists change and refreshes without stale unread state
    mr_btns = [b for b in at.button if "Mark Read" in str(b.label)]
    assert len(mr_btns) == 1
    mr_btns[0].click().run()
    assert len(at.exception) == 0
    assert notif_db_calls == 0
    updated = orig_list_notifs(db_path, actor=alice, target_user_id=alice.id)
    assert all(bool(n["is_read"]) for n in updated)


def test_coach_lazy_vacancy_grounding_respects_include_profile_false(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When include_profile=False, lazy vacancy grounding receives profile={} and omits profile data."""
    import views.coach_view as cv_mod
    from careerlens.constants import IT_CATEGORY_NAMES

    db_path, settings, alice, _bob, _admin = _seed(tmp_path)
    repos.update_privacy_preferences(
        db_path,
        actor=alice,
        target_user_id=alice.id,
        consent_resume_storage=True,
        consent_analytics_aggregation=True,
        consent_external_ai=True,
        retention_days=180,
    )
    repos.upsert_user_career_profile(
        db_path,
        actor=alice,
        target_user_id=alice.id,
        target_category_name=IT_CATEGORY_NAMES[0],
        preferred_city="Pune",
        remote_preference="remote",
        experience_level="senior",
        weekly_study_hours=15,
        self_assessed_skills=["Rust"],
        career_goal_note="Systems Engineer",
    )

    monkeypatch.setattr(cv_mod, "get_runtime_settings", lambda: settings)
    seen_gather: list[dict[str, Any]] = []
    seen_dispatch: list[dict[str, Any]] = []

    def _spy_gather(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        seen_gather.append(dict(kwargs))
        return []

    def _spy_stream(*args: Any, **kwargs: Any) -> Any:
        seen_dispatch.append(dict(kwargs.get("workspace_context") or {}))
        return iter(["Helpful plan."]), type(
            "_Outcome",
            (),
            {
                "text": "Helpful plan.",
                "provider_name": "gemini",
                "used_fallback": False,
                "error_message": None,
                "error_code": None,
                "error_hint": None,
                "visual_payload": {},
            },
        )()

    monkeypatch.setattr(cv_mod, "_gather_matching_vacancies_for_coach", _spy_gather)
    monkeypatch.setattr(cv_mod, "stream_coach_reply", _spy_stream)
    monkeypatch.setattr(
        cv_mod,
        "plan_coach_response_intent",
        lambda *a, **kw: type("_Plan", (), {"requires_live_jobs": False, "job_filter": None})(),
    )

    def _submit(include_profile: bool) -> None:
        seen_gather.clear()
        seen_dispatch.clear()
        at = AppTest.from_string(
            f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.coach_view import render_coach_page
render_coach_page()
""",
            default_timeout=25,
        )
        at.session_state["careerlens_user_id"] = alice.id
        at.session_state["cl_coach_include_profile"] = include_profile
        at.session_state["cl_coach_is_fresh_new_chat"] = True
        at.session_state["cl_coach_conv_id"] = f"test-inc-prof-{include_profile}"
        at.run()
        assert len(at.exception) == 0
        sq_btns = [b for b in at.button if b.key == "cl_coach_sq_btn_0"]
        assert len(sq_btns) == 1
        sq_btns[0].click().run()
        assert len(at.exception) == 0

    _submit(False)
    assert len(seen_gather) == 1
    assert seen_gather[0]["profile"] == {}
    assert "Rust" not in seen_gather[0]["extracted_names"]
    assert len(seen_dispatch) == 1
    assert seen_dispatch[0]["preferred_city"] is None
    assert seen_dispatch[0]["target_category"] is None
    assert seen_dispatch[0]["experience_level"] is None
    assert "Rust" not in seen_dispatch[0]["extracted_skills"]

    _submit(True)
    assert len(seen_gather) == 1
    assert seen_gather[0]["profile"]["preferred_city"] == "Pune"
    assert "Rust" in seen_gather[0]["extracted_names"]
    assert len(seen_dispatch) == 1
    assert seen_dispatch[0]["preferred_city"] == "Pune"
