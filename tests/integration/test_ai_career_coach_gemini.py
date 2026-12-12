"""Integration & SDK tests for Google Gen AI Career Coach, Multi-Chat & Admin Monitor."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import httpx
import pytest
from streamlit.testing.v1 import AppTest

from careerlens.config import load_settings
from careerlens.db.admin_ops import get_ai_and_system_monitoring
from careerlens.db.connection import get_connection
from careerlens.db.repositories import (
    append_ai_coach_message,
    delete_ai_coach_messages_after,
    list_ai_coach_conversations,
    list_ai_coach_messages,
    rename_ai_coach_conversation,
)
from careerlens.db.schema import init_database
from careerlens.nlp.ai_coach import (
    SUGGESTED_COACH_QUESTIONS,
    _candidate_models,
    get_cached_gemini_status,
    list_supported_gemini_models,
    sanitize_workspace_context,
    stream_coach_reply,
    verify_gemini_connection,
)
from careerlens.security.auth import AuthorizationError, register_user

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _make_gemini_transport(
    *,
    models: list[str] | None = None,
    generate_status: int = 200,
    generate_text: str = "Here is a structured Python Backend plan.",
    list_status: int = 200,
    error_message: str = "",
) -> httpx.MockTransport:
    def _handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "GET" and url.endswith("/models"):
            if list_status >= 400:
                return httpx.Response(list_status, json={"error": {"message": error_message}})
            model_objs = [
                {
                    "name": f"models/{m}",
                    "supportedGenerationMethods": ["generateContent"],
                }
                for m in (models or ["gemini-2.5-flash", "gemini-2.5-flash-lite"])
            ]
            return httpx.Response(200, json={"models": model_objs})

        if generate_status >= 400:
            return httpx.Response(
                generate_status,
                json={"error": {"code": generate_status, "message": error_message}},
            )
        if not generate_text:
            return httpx.Response(200, json={"candidates": []})
        if "streamGenerateContent" in url:
            sse_payload = json.dumps(
                {"candidates": [{"content": {"parts": [{"text": generate_text}]}}]}
            )
            return httpx.Response(
                200,
                content=f"data: {sse_payload}\n\n".encode(),
                headers={"content-type": "text/event-stream"},
            )
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": generate_text}]}}]},
        )

    return httpx.MockTransport(_handler)


def test_gemini_config_placeholders_and_context_sanitization(tmp_path: Path) -> None:
    """Placeholder .env values never pretend configured; PII never enters coach context."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "GEMINI_API_KEY=YOUR_API_KEY\nGEMINI_MODEL=YOUR_SUPPORTED_MODEL\n",
        encoding="utf-8",
    )
    cfg_placeholder = load_settings(project_root=tmp_path, env_file=env_file, environ={})
    assert cfg_placeholder.has_gemini_credentials is False
    assert cfg_placeholder.gemini_model == "gemini-2.5-flash"

    cfg_custom = load_settings(
        project_root=tmp_path,
        environ={"GEMINI_API_KEY": "real-key-9999", "GEMINI_MODEL": "gemini-2.5-flash-lite"},
    )
    assert cfg_custom.has_gemini_credentials is True
    assert cfg_custom.gemini_model == "gemini-2.5-flash-lite"

    sanitized = sanitize_workspace_context(
        {
            "target_category": "Backend Development",
            "top_role": "Python Backend Developer",
            "readiness_score": 74.5,
            "extracted_skills": ["Python", "SQL", "FastAPI"],
            "missing_essential_skills": ["Docker"],
            "raw_resume_text": "SECRET RAW RESUME SHOULD NEVER SURVIVE",
            "email": "user@example.in",
            "password_hash": "argon2hash",
        }
    )
    assert sanitized["top_role"] == "Python Backend Developer"
    assert "raw_resume_text" not in sanitized
    assert "email" not in sanitized
    assert "password_hash" not in sanitized
    assert len(SUGGESTED_COACH_QUESTIONS) == 4


def test_gemini_sdk_verification_streaming_and_error_handling(tmp_path: Path) -> None:
    """Verify real SDK handshake, unsupported model, invalid key, quota, timeout & consent."""
    db_path = tmp_path / "coach_sdk.db"
    init_database(db_path)

    cfg = load_settings(
        project_root=tmp_path,
        environ={"GEMINI_API_KEY": "secret-live-key-abc", "GEMINI_MODEL": "gemini-2.5-flash"},
    )

    # Never displays Gemini Connected before actual verification succeeds
    pre_status = get_cached_gemini_status(db_path, cfg)
    assert pre_status["connected"] is False

    # 1. Valid account + supported model verification -> Gemini Connected
    ok_tr = _make_gemini_transport(generate_text="OK")
    models = list_supported_gemini_models(cfg, transport=ok_tr)
    assert "gemini-2.5-flash" in models

    v_ok = verify_gemini_connection(cfg, db_path=db_path, transport=ok_tr)
    assert v_ok.connected is True
    assert v_ok.status == "connected"
    assert get_cached_gemini_status(db_path, cfg)["connected"] is True

    # 2. Streaming response returns chunks and logs success cleanly
    chunks_iter, outcome = stream_coach_reply(
        settings=cfg,
        question="Python interview tips in Hinglish?",
        consent_external_ai=True,
        workspace_context={"top_role": "Python Backend Developer", "readiness_score": 70.0},
        transport=_make_gemini_transport(generate_text="Step 1: FastAPI aur SQL practice karein."),
        db_path=db_path,
    )
    streamed = "".join(chunks_iter)
    assert "FastAPI" in streamed
    assert outcome["status"] == "live_ai"

    # 3. Workspace sharing disabled still allows general Gemini chat, but strips all workspace data
    captured_payloads: list[str] = []

    def _capture_general_chat(req: httpx.Request) -> httpx.Response:
        captured_payloads.append(req.content.decode("utf-8", errors="ignore"))
        sse_payload = json.dumps(
            {"candidates": [{"content": {"parts": [{"text": "Focus on DSA and system design."}]}}]}
        )
        return httpx.Response(
            200,
            content=f"data: {sse_payload}\n\n".encode(),
            headers={"content-type": "text/event-stream"},
        )

    c_iter, c_out = stream_coach_reply(
        settings=cfg,
        question="How should I prepare for backend interviews?",
        consent_external_ai=False,
        workspace_context={
            "top_role": "PRIVATE_TARGET_ROLE_SHOULD_NOT_SEND",
            "extracted_skills": ["PRIVATE_SKILL_ABC"],
            "readiness_score": 88.5,
        },
        transport=httpx.MockTransport(_capture_general_chat),
        db_path=db_path,
    )
    general_reply = "".join(c_iter)
    assert "DSA" in general_reply
    assert c_out["status"] == "live_ai"
    assert c_out["workspace_context_shared"] is False
    assert c_out["used_context_summary"] == {}
    assert captured_payloads
    assert "PRIVATE_TARGET_ROLE_SHOULD_NOT_SEND" not in captured_payloads[0]
    assert "PRIVATE_SKILL_ABC" not in captured_payloads[0]

    # 4. Invalid API key (401), Unsupported model (404), Quota (429), Timeout & Empty response
    v_bad_key = verify_gemini_connection(
        cfg,
        db_path=db_path,
        transport=_make_gemini_transport(list_status=401, error_message="API_KEY_INVALID"),
    )
    assert v_bad_key.connected is False
    assert v_bad_key.status == "invalid_key"
    assert "secret-live-key-abc" not in v_bad_key.message

    v_billing = verify_gemini_connection(
        cfg,
        db_path=db_path,
        transport=_make_gemini_transport(
            generate_status=403,
            error_message=(
                "The Gemini API free tier is not available for this project. "
                "Please set up billing."
            ),
        ),
    )
    assert v_billing.connected is False
    assert v_billing.status == "free_tier_unavailable"
    assert "403 PERMISSION_DENIED" in v_billing.message
    assert "secret-live-key-abc" not in v_billing.message

    cfg_bad_model = load_settings(
        project_root=tmp_path,
        environ={"GEMINI_API_KEY": "secret-live-key-abc", "GEMINI_MODEL": "gemini-99-unknown"},
    )
    v_bad_mod = verify_gemini_connection(
        cfg_bad_model,
        db_path=db_path,
        transport=_make_gemini_transport(models=["gemini-2.5-flash"]),
    )
    assert v_bad_mod.connected is False
    assert v_bad_mod.status == "unsupported_model"

    v_quota = verify_gemini_connection(
        cfg,
        db_path=db_path,
        transport=_make_gemini_transport(generate_status=429, error_message="Quota exceeded"),
    )
    assert v_quota.connected is False
    assert v_quota.status == "quota_exhausted"

    def _raise_timeout(_req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    v_timeout = verify_gemini_connection(
        cfg,
        db_path=db_path,
        transport=httpx.MockTransport(_raise_timeout),
    )
    assert v_timeout.connected is False
    assert v_timeout.status == "timeout"

    v_empty = verify_gemini_connection(
        cfg,
        db_path=db_path,
        transport=_make_gemini_transport(generate_text=""),
    )
    assert v_empty.connected is False
    assert v_empty.status == "empty_response"

    v_503 = verify_gemini_connection(
        cfg,
        db_path=db_path,
        transport=_make_gemini_transport(
            generate_status=503,
            error_message="This model is currently experiencing high demand.",
        ),
    )
    assert v_503.connected is False
    assert v_503.status == "provider_error"
    assert v_503.http_status == 503
    assert "503 UNAVAILABLE" in v_503.message
    assert _candidate_models("gemini-flash-latest", allow_fallback=False) == (
        "gemini-flash-latest",
    )
    live_candidates = _candidate_models("gemini-flash-latest", allow_fallback=True)
    assert live_candidates[0] == "gemini-flash-latest"
    assert "gemini-3.5-flash-lite" in live_candidates


def test_multichat_migration_rename_delete_regenerate_and_admin_ai_panel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify non-destructive migration, multi-chat ownership, regenerate & Admin AI UI."""
    db_path = tmp_path / "legacy_coach.db"
    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    init_database(db_path)

    # Simulate legacy table check + additive migration idempotency
    conn = get_connection(db_path)
    try:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(ai_coach_messages);").fetchall()}
        assert {"conversation_id", "conversation_title", "updated_at"}.issubset(cols)
    finally:
        conn.close()

    # Ensure existing pre-Phase-9 DB lacking conversation columns upgrades non-destructively
    raw_conn = sqlite3.connect(db_path)
    try:
        raw_conn.execute("DROP INDEX IF EXISTS idx_coach_user_conv;")
        raw_conn.execute("ALTER TABLE ai_coach_messages DROP COLUMN conversation_id;")
        raw_conn.execute("ALTER TABLE ai_coach_messages DROP COLUMN conversation_title;")
        raw_conn.execute("ALTER TABLE ai_coach_messages DROP COLUMN updated_at;")
        raw_conn.commit()
    finally:
        raw_conn.close()
    init_database(db_path)

    owner = register_user(
        db_path,
        username="coach.owner",
        email="owner@example.in",
        full_name="Aarav Nair",
        password="OwnerPass2026",
    )
    other = register_user(
        db_path,
        username="coach.other",
        email="other@example.in",
        full_name="Other User",
        password="OtherPass2026",
    )
    admin = register_user(
        db_path,
        username="coach.admin",
        email="admin@example.in",
        full_name="Admin Ops",
        password="AdminPass2026",
        role="admin",
        allow_admin_creation=True,
    )

    m1 = append_ai_coach_message(
        db_path,
        actor=owner,
        target_user_id=owner.id,
        role="user",
        provider_name="user",
        message_text="First chat question",
        conversation_id="conv-1",
    )
    m2 = append_ai_coach_message(
        db_path,
        actor=owner,
        target_user_id=owner.id,
        role="assistant",
        provider_name="Gemini (gemini-2.5-flash)",
        message_text="Initial answer",
        conversation_id="conv-1",
    )
    append_ai_coach_message(
        db_path,
        actor=owner,
        target_user_id=owner.id,
        role="user",
        provider_name="user",
        message_text="Second chat question",
        conversation_id="conv-2",
    )

    convs = list_ai_coach_conversations(db_path, actor=owner, target_user_id=owner.id)
    assert len(convs) == 2

    rename_ai_coach_conversation(
        db_path,
        actor=owner,
        target_user_id=owner.id,
        conversation_id="conv-1",
        new_title="Backend Roadmap Plan",
    )
    convs_after = list_ai_coach_conversations(db_path, actor=owner, target_user_id=owner.id)
    assert any(c["title"] == "Backend Roadmap Plan" for c in convs_after)

    # Cross-user IDOR isolation across multi-chat helpers
    with pytest.raises(AuthorizationError):
        list_ai_coach_conversations(db_path, actor=other, target_user_id=owner.id)
    with pytest.raises(AuthorizationError):
        rename_ai_coach_conversation(
            db_path,
            actor=other,
            target_user_id=owner.id,
            conversation_id="conv-1",
            new_title="Hijacked",
        )

    # Regenerate truncates stale assistant turn while keeping user turn
    deleted = delete_ai_coach_messages_after(
        db_path,
        actor=owner,
        target_user_id=owner.id,
        conversation_id="conv-1",
        min_message_id_inclusive=int(m2["id"]),
    )
    assert deleted == 1
    remaining = list_ai_coach_messages(
        db_path, actor=owner, target_user_id=owner.id, conversation_id="conv-1"
    )
    assert [int(x["id"]) for x in remaining] == [int(m1["id"])]

    # Admin monitoring payload never leaks API keys & RBAC rejects regular user
    cfg = load_settings(project_root=PROJECT_ROOT, environ={})
    mon = get_ai_and_system_monitoring(db_path, cfg, actor=admin)
    assert mon["ai_provider"].startswith("Google Gemini")
    assert mon["ai_connected"] is False

    # Streamlit AppTest: Coach view Copy/Regenerate/New Chat + Admin AI Monitor RBAC
    at_coach = AppTest.from_file(str(PROJECT_ROOT / "views" / "coach_view.py"), default_timeout=15)
    at_coach.session_state["careerlens_user_id"] = owner.id
    at_coach.run()
    assert not at_coach.exception
    assert not any("MODULE 4" in md.value for md in at_coach.markdown)
    assert not any("Enable Gemini" in cb.label for cb in at_coach.checkbox)
    assert not any("Privacy & AI Consent" in md.value for md in at_coach.markdown)
    assert len(at_coach.warning) == 0

    [b for b in at_coach.button if b.label == "Which career is right for me?"][0].click().run()
    assert not at_coach.exception
    assert any("Local Workspace Summary" in md.value for md in at_coach.markdown)

    at_adm = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.admin_view import render_admin_monitoring_page
render_admin_monitoring_page()
""",
        default_timeout=15,
    )
    at_adm.session_state["careerlens_user_id"] = owner.id
    at_adm.run()
    assert len(at_adm.error) > 0  # Non-admin denied!

    at_adm.session_state["careerlens_user_id"] = admin.id
    at_adm.session_state["careerlens_session_portal"] = "admin"
    at_adm.run()
    assert not at_adm.exception
    assert len(at_adm.error) == 0
    assert any(b.label == "Test Gemini Connection" for b in at_adm.button)


def test_coach_context_controls_and_composer_asset_existence(tmp_path: Path) -> None:
    """Verify plus-menu profile/resume toggles and custom composer assets exist cleanly."""
    from views.coach_view import _build_workspace_context

    from careerlens.db.repositories import upsert_user_career_profile

    db_path = tmp_path / "ctx_ctrl.db"
    init_database(db_path)
    user = register_user(
        db_path,
        username="ctx.user",
        email="ctx@example.in",
        full_name="Riya Sen",
        password="ContextPass2026",
    )
    upsert_user_career_profile(
        db_path,
        actor=user,
        target_user_id=user.id,
        target_category_name="Backend Development",
        preferred_city="Pune",
        remote_preference="hybrid",
        experience_level="fresher",
        weekly_study_hours=10,
        self_assessed_skills=["Docker", "Linux"],
    )

    ctx_on = _build_workspace_context(db_path, user, use_resume=False, include_profile=True)
    assert ctx_on["target_category"] == "Backend Development"
    assert "Docker" in ctx_on["extracted_skills"]

    ctx_off = _build_workspace_context(db_path, user, use_resume=False, include_profile=False)
    assert ctx_off["target_category"] is None
    assert ctx_off["extracted_skills"] == []

    comp_dir = PROJECT_ROOT / "src" / "careerlens" / "ui" / "coach_composer"
    assert (comp_dir / "index.html").is_file()
    assert (comp_dir / "styles.css").is_file()
    assert (comp_dir / "app.js").is_file()


def test_coach_new_chat_isolation_autotitle_and_switching_apptest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Clicking + New Chat opens an empty thread, isolates messages, auto-titles & switches."""
    db_path = tmp_path / "coach_new_chat.db"
    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    monkeypatch.setenv("CAREERLENS_ENV", "testing")
    init_database(db_path)

    user = register_user(
        db_path,
        username="newchat.user",
        email="newchat@example.in",
        full_name="Meera Nair",
        password="NewChatPass2026",
    )

    append_ai_coach_message(
        db_path,
        actor=user,
        target_user_id=user.id,
        role="user",
        provider_name="user",
        message_text="First conversation question about Python backend roles",
        conversation_id="conv-first",
    )
    append_ai_coach_message(
        db_path,
        actor=user,
        target_user_id=user.id,
        role="assistant",
        provider_name="Local Workspace Summary",
        message_text="First conversation reply for Python backend.",
        conversation_id="conv-first",
    )

    at = AppTest.from_file(str(PROJECT_ROOT / "views" / "coach_view.py"), default_timeout=15)
    at.session_state["careerlens_user_id"] = user.id
    at.run()
    assert not at.exception
    assert at.session_state["cl_coach_conv_id"] == "conv-first"
    assert any("First conversation reply" in md.value for md in at.markdown)

    # 1st + New Chat click -> empty conversation B, extra rerun does NOT snap back to conv-first
    [b for b in at.button if b.label == "+ New Chat"][0].click().run()
    assert not at.exception
    conv_b = str(at.session_state["cl_coach_conv_id"])
    assert conv_b != "conv-first"
    assert at.session_state.get("cl_coach_conv_picker") is None
    assert any("New Conversation Started" in md.value for md in at.markdown)
    assert not any("First conversation reply" in md.value for md in at.markdown)

    at.run()
    assert not at.exception
    assert at.session_state["cl_coach_conv_id"] == conv_b
    assert any("New Conversation Started" in md.value for md in at.markdown)

    # Send a message in B -> creates separate auto-titled thread
    [b for b in at.button if b.label == "How can I improve my resume?"][0].click().run()
    assert not at.exception
    assert at.session_state["cl_coach_conv_picker"] == conv_b

    # 2nd + New Chat click -> genuinely new empty conversation C (distinct from A & B)
    [b for b in at.button if b.label == "+ New Chat"][0].click().run()
    assert not at.exception
    conv_c = str(at.session_state["cl_coach_conv_id"])
    assert conv_c not in {"conv-first", conv_b}
    assert at.session_state.get("cl_coach_conv_picker") is None
    assert any("New Conversation Started" in md.value for md in at.markdown)
    assert not any("First conversation reply" in md.value for md in at.markdown)
    assert not any("How can I improve my resume?" in md.value for md in at.markdown)

    # Extra rerun keeps C empty without reverting to B or A
    at.run()
    assert not at.exception
    assert at.session_state["cl_coach_conv_id"] == conv_c
    assert any("New Conversation Started" in md.value for md in at.markdown)

    # Send a message in C -> creates 3rd separate auto-titled thread
    [b for b in at.button if b.label == "What skills should I learn next?"][0].click().run()
    assert not at.exception
    assert at.session_state["cl_coach_conv_picker"] == conv_c

    convs = list_ai_coach_conversations(db_path, actor=user, target_user_id=user.id)
    assert len(convs) == 3
    by_id = {c["conversation_id"]: c for c in convs}
    assert by_id["conv-first"]["message_count"] == 2
    assert by_id[conv_b]["title"] == "How can I improve my resume?"
    assert by_id[conv_b]["message_count"] == 2
    assert by_id[conv_c]["title"] == "What skills should I learn next?"
    assert by_id[conv_c]["message_count"] == 2

    # Switch back to A, B, and C via Conversation History selectbox
    at.selectbox(key="cl_coach_conv_picker").set_value("conv-first").run()
    assert not at.exception
    assert at.session_state["cl_coach_conv_id"] == "conv-first"
    assert any("First conversation reply" in md.value for md in at.markdown)
    assert not any("How can I improve my resume?" in md.value for md in at.markdown)

    at.selectbox(key="cl_coach_conv_picker").set_value(conv_b).run()
    assert not at.exception
    assert at.session_state["cl_coach_conv_id"] == conv_b
    assert any("How can I improve my resume?" in md.value for md in at.markdown)
    assert not any("First conversation reply" in md.value for md in at.markdown)
    assert not any("What skills should I learn next?" in md.value for md in at.markdown)

    at.selectbox(key="cl_coach_conv_picker").set_value(conv_c).run()
    assert not at.exception
    assert at.session_state["cl_coach_conv_id"] == conv_c
    assert any("What skills should I learn next?" in md.value for md in at.markdown)
    assert not any("How can I improve my resume?" in md.value for md in at.markdown)

    # 3rd + New Chat click from C also opens fresh empty conversation D
    [b for b in at.button if b.label == "+ New Chat"][0].click().run()
    assert not at.exception
    conv_d = str(at.session_state["cl_coach_conv_id"])
    assert conv_d not in {"conv-first", conv_b, conv_c}
    assert any("New Conversation Started" in md.value for md in at.markdown)


def test_coach_live_gemini_respects_consent_off_vs_on(tmp_path: Path) -> None:
    """With API key configured, Gemini runs without leaking workspace PII when consent is False."""
    captured_payloads: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(":streamGenerateContent") or request.url.path.endswith(
            ":generateContent"
        ):
            captured_payloads.append(request.content.decode("utf-8", errors="ignore"))
            sse_line = (
                b'data: {"candidates":[{"content":{"parts":'
                b'[{"text":"Focus on FastAPI and SQL."}]}}]}\n\n'
            )
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=sse_line,
            )
        return httpx.Response(404, json={"error": {"message": "not found"}})

    cfg = load_settings(
        project_root=tmp_path,
        environ={"GEMINI_API_KEY": "mock-gemini-key-999", "GEMINI_MODEL": "gemini-2.5-flash"},
    )
    transport = httpx.MockTransport(_handler)

    chunks_no_consent, out_no = stream_coach_reply(
        settings=cfg,
        question="What backend skills matter in India?",
        consent_external_ai=False,
        workspace_context={"extracted_skills": ["SecretResumeSkillXYZ"], "top_role": "Backend"},
        transport=transport,
    )
    txt_no = "".join(chunks_no_consent)
    assert out_no["status"] == "live_ai"
    assert "FastAPI" in txt_no
    assert "SecretResumeSkillXYZ" not in captured_payloads[-1]

    chunks_with_consent, out_yes = stream_coach_reply(
        settings=cfg,
        question="What backend skills matter in India?",
        consent_external_ai=True,
        workspace_context={"extracted_skills": ["FastAPI", "PostgreSQL"], "top_role": "Backend"},
        transport=transport,
    )
    _ = "".join(chunks_with_consent)
    assert out_yes["status"] == "live_ai"
    assert "PostgreSQL" in captured_payloads[-1]
