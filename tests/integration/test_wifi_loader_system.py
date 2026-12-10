"""Tests for exact Uiverse WiFi loader integration, error cleanup, and zero cartoon loaders."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from careerlens.ui.components import (
    build_wifi_loader_html,
    build_wifi_loader_overlay_html,
    render_dashboard_boot_splash,
    wifi_loading_overlay,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_uiverse_wifi_loader_markup_and_attribution() -> None:
    """WiFi loader preserves exact Uiverse SVG rings, Searching label, and zero 3D images."""
    html_snippet = build_wifi_loader_html()
    assert 'id="wifi-loader"' in html_snippet
    assert 'class="circle-outer"' in html_snippet
    assert 'class="circle-middle"' in html_snippet
    assert 'class="circle-inner"' in html_snippet
    assert 'data-text="Searching"' in html_snippet
    assert "<img" not in html_snippet
    assert "auth_character" not in html_snippet

    overlay_html = build_wifi_loader_overlay_html(server_managed=True, loader_id=None)
    assert "cl-wifi-overlay" in overlay_html
    assert "cl-wifi-server-overlay" in overlay_html
    assert 'id="wifi-loader"' not in overlay_html


def test_wifi_loading_overlay_always_clears_on_success_and_error() -> None:
    """wifi_loading_overlay renders centered loader then empties on both success and failure."""

    class _FakeHolder:
        def __init__(self) -> None:
            self.rendered: list[str] = []
            self.emptied: int = 0

        def markdown(self, body: str, **kwargs: object) -> None:
            _ = kwargs
            self.rendered.append(body)

        def empty(self) -> None:
            self.emptied += 1

    holder_ok = _FakeHolder()
    with patch("careerlens.ui.components.st.empty", return_value=holder_ok):
        with wifi_loading_overlay():
            assert len(holder_ok.rendered) == 1
            assert "cl-wifi-server-overlay" in holder_ok.rendered[0]
            assert holder_ok.emptied == 0
    assert holder_ok.emptied == 1

    holder_err = _FakeHolder()
    with patch("careerlens.ui.components.st.empty", return_value=holder_err):
        with pytest.raises(RuntimeError, match="boom"):
            with wifi_loading_overlay():
                assert len(holder_err.rendered) == 1
                raise RuntimeError("boom")
    assert holder_err.emptied == 1


def test_styles_and_views_remove_old_spinners_and_cartoon_status() -> None:
    """CSS hides Streamlit running-character status widget and keeps exact Uiverse keyframes."""
    css_text = (PROJECT_ROOT / "assets" / "styles.css").read_text(encoding="utf-8")
    assert "https://uiverse.io/mobinkakei/pink-deer-76" in css_text
    assert '[data-testid="stStatusWidget"]' in css_text
    assert "--front-color: #4f29f0;" in css_text
    assert "--back-color: #c3c8de;" in css_text
    assert "--text-color: #414856;" in css_text
    for kf in ("circle-outer135", "circle-middle6123", "circle-inner162", "text-animation76"):
        assert f"@keyframes {kf}" in css_text

    # Ensure no competing inline spinners/thinking pills remain in interactive views
    for rel in (
        "views/jobs_view.py",
        "views/internships_view.py",
        "views/resume_view.py",
        "views/recommendations_view.py",
        "views/roadmap_view.py",
        "views/coach_view.py",
        "views/admin_view.py",
    ):
        src = (PROJECT_ROOT / rel).read_text(encoding="utf-8")
        assert "with st.spinner(" not in src, f"Legacy st.spinner found in {rel}"
        assert "cl-search-loading-pill" not in src
        assert "cl-thinking-pill" not in src

    rendered_boot: list[str] = []
    with patch(
        "careerlens.ui.components.st.markdown",
        side_effect=lambda s, **kw: rendered_boot.append(s),
    ):
        render_dashboard_boot_splash()
    assert len(rendered_boot) == 1
    assert "cl-wifi-boot-once" in rendered_boot[0]
    assert "cl-wifi-loader" in rendered_boot[0]


def test_ai_coach_excludes_global_wifi_loader_and_uses_inline_typing() -> None:
    """AI Coach uses inline typing indicators, disables global blur overlay, and handles retry."""
    coach_src = (PROJECT_ROOT / "views" / "coach_view.py").read_text(encoding="utf-8")
    composer_js = (
        PROJECT_ROOT / "src" / "careerlens" / "ui" / "coach_composer" / "app.js"
    ).read_text(encoding="utf-8")
    runtime_src = (PROJECT_ROOT / "src" / "careerlens" / "ui" / "runtime.py").read_text(
        encoding="utf-8"
    )
    css_text = (PROJECT_ROOT / "assets" / "styles.css").read_text(encoding="utf-8")
    jobs_src = (PROJECT_ROOT / "views" / "jobs_view.py").read_text(encoding="utf-8")

    # Coach must NOT invoke global full-page Pink Deer blur overlay
    assert "wifi_loading_overlay" not in coach_src
    assert "cl-wifi-server-overlay" not in coach_src
    assert 'key="cl_coach_retry_btn"' in coach_src

    # Global Pink Deer overlay remains intact for non-Coach pages like Jobs
    assert "wifi_loading_overlay" in jobs_src

    # Composer sets immediate lock and emits inline typing event instead of full-page loader
    assert "cl:wifi-loader-show" not in composer_js
    assert "cl:coach-typing-start" in composer_js
    assert "isThinking = true;" in composer_js

    # Runtime excludes Coach route/containers from global Pink Deer overlay
    assert "isCoachContext" in runtime_src
    assert "showCoachTyping" in runtime_src
    assert "cl:coach-typing-start" in runtime_src
    assert "data-cl-coach-busy" in runtime_src

    # CSS styling for inline typing card, dots, and error card
    assert ".cl-coach-typing-card" in css_text
    assert ".cl-typing-dots" in css_text
    assert "@keyframes clCoachTypingDot" in css_text
    assert ".cl-coach-error-card" in css_text

    # Handoff helper clears inline indicator strictly on first streamed token
    from views.coach_view import _inline_typing_markup, _stream_with_typing_handoff

    markup = _inline_typing_markup()
    assert "cl-coach-typing-card" in markup
    assert 'data-cl-server-typing="1"' in markup

    class _TypingHolder:
        def __init__(self) -> None:
            self.cleared = 0

        def empty(self) -> None:
            self.cleared += 1

    holder = _TypingHolder()
    chunks = list(_stream_with_typing_handoff(["", "Hello ", "there!"], holder))
    assert chunks == ["", "Hello ", "there!"]
    assert holder.cleared == 1

    empty_holder = _TypingHolder()
    assert list(_stream_with_typing_handoff([], empty_holder)) == []
    assert empty_holder.cleared == 1


def test_ai_coach_api_error_recovery_and_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Simulated Coach API failure shows inline error + working Retry without full-page blur."""
    import views.coach_view as coach_view
    from streamlit.testing.v1 import AppTest

    from careerlens.db.repositories import list_ai_coach_conversations, list_ai_coach_messages
    from careerlens.db.schema import init_database
    from careerlens.security.auth import register_user

    db_path = tmp_path / "coach_retry.db"
    uploads_dir = tmp_path / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    init_database(db_path)
    user = register_user(
        db_path,
        username="coach.retry.u1",
        full_name="Coach Retry User",
        email="coach.retry.u1@example.com",
        password="RetryUser2026!",
    )

    monkeypatch.setenv("CAREERLENS_DB_PATH", str(db_path))
    monkeypatch.setenv("CAREERLENS_UPLOADS_DIR", str(uploads_dir))
    monkeypatch.setenv("CAREERLENS_ENV", "testing")

    call_count = {"n": 0}

    def _flaky_stream_reply(**kwargs: object):
        _ = kwargs
        call_count["n"] += 1
        if call_count["n"] == 1:
            raise RuntimeError("Simulated temporary AI service outage")
        return iter(["Recovered coaching advice!"]), {
            "status": "live_ai",
            "provider_label": "Gemini 2.5 Flash",
            "full_text": "Recovered coaching advice!",
            "used_context_summary": {},
            "visual_payload": {},
        }

    monkeypatch.setattr(coach_view, "stream_coach_reply", _flaky_stream_reply)

    at = AppTest.from_string(
        f"""
import sys
sys.path.insert(0, r"{PROJECT_ROOT}")
sys.path.insert(0, r"{PROJECT_ROOT / 'src'}")
from views.coach_view import render_coach_page
render_coach_page()
""",
        default_timeout=20,
    )
    at.session_state["careerlens_user_id"] = user.id
    at.run()
    assert len(at.exception) == 0

    # Click first quick-prompt button -> triggers first (failing) call cleanly
    sq_btn = next(b for b in at.button if "cl_coach_sq_btn_0" in str(b.key or ""))
    sq_btn.click().run()
    assert len(at.exception) == 0
    assert call_count["n"] == 1

    md_after_fail = "\n".join(m.value for m in at.markdown)
    assert "cl-coach-error-card" in md_after_fail
    assert "cl-wifi-server-overlay" not in md_after_fail

    # Click Retry -> recovers without duplicating user message
    retry_btn = next(b for b in at.button if "cl_coach_retry_btn" in str(b.key or ""))
    retry_btn.click().run()
    assert len(at.exception) == 0
    assert call_count["n"] == 2

    md_after_retry = "\n".join(m.value for m in at.markdown)
    assert "Recovered coaching advice!" in md_after_retry
    assert "cl-coach-error-card" not in md_after_retry

    convs = list_ai_coach_conversations(db_path, actor=user, target_user_id=user.id)
    assert len(convs) >= 1
    msgs = list_ai_coach_messages(
        db_path,
        actor=user,
        target_user_id=user.id,
        conversation_id=str(convs[0]["conversation_id"]),
    )
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[1]["message_text"] == "Recovered coaching advice!"


def test_post_login_brand_reveal_sets_flag_and_uses_brand_gradient(
    tmp_path: Path,
) -> None:
    """Successful login & auto-register queue the non-black purple/blue brand reveal once."""
    from views.auth_view import dispatch_auth_submission

    from careerlens.db.schema import init_database
    from careerlens.security.auth import register_user

    db_path = tmp_path / "post_login.db"
    init_database(db_path)
    register_user(
        db_path,
        username="pl.student",
        email="pl.student@example.com",
        full_name="Priya Sharma",
        password="BrandReveal2026!",
    )

    session_bad: dict[str, object] = {}
    bad = dispatch_auth_submission(
        db_path,
        {"action": "login", "identifier": "pl.student", "password": "WrongPassword!"},
        session=session_bad,
    )
    assert bad.authenticated is False
    assert "_cl_post_login_reveal" not in session_bad

    session_ok: dict[str, object] = {}
    ok = dispatch_auth_submission(
        db_path,
        {"action": "login", "identifier": "pl.student", "password": "BrandReveal2026!"},
        session=session_ok,
    )
    assert ok.authenticated is True
    assert session_ok.get("_cl_post_login_reveal") is True

    css_text = (PROJECT_ROOT / "assets" / "styles.css").read_text(encoding="utf-8")
    assert ".cl-post-login-reveal" in css_text
    assert "#4f25cd" in css_text
    assert "#6d4aff" in css_text
    assert "#7c3aed" in css_text
    assert "@keyframes clPlLogoSeq" in css_text
    assert "@keyframes clPlWordSeq" in css_text
    assert "backdrop: #000" not in css_text
    app_src = (PROJECT_ROOT / "app.py").read_text(encoding="utf-8")
    assert "render_post_login_brand_reveal()" in app_src

