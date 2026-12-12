"""Playwright E2E tests for the redesigned AI Career Coach, parallax hero & mobile UI."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

from careerlens.data_pipeline.ingestor import activate_dataset_version, stage_dataset_bundle
from careerlens.data_pipeline.validators import validate_and_deduplicate_bundle
from careerlens.db.repositories import save_readiness_snapshot, upsert_user_career_profile
from careerlens.db.schema import init_database
from careerlens.security.auth import register_user

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _resolve_chromium_executable(default_path: str) -> str | None:
    if Path(default_path).is_file():
        return None
    roots = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright",
        Path.home() / "AppData" / "Local" / "ms-playwright",
    ]
    for root in roots:
        if not root.is_dir():
            continue
        shell_glob = (
            "chromium_headless_shell-*/chrome-headless-shell-win64/chrome-headless-shell.exe"
        )
        candidates = sorted(root.glob(shell_glob), reverse=True)
        candidates.extend(sorted(root.glob("chromium-*/chrome-win64/chrome.exe"), reverse=True))
        for cand in candidates:
            if cand.is_file():
                return str(cand)
    return None


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_server_ready(url: str, timeout_seconds: float = 25.0) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            resp = httpx.get(url, timeout=1.5, trust_env=False)
            if resp.status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.35)
    raise RuntimeError(f"Streamlit server did not become ready at {url}")


def test_coach_ui_reference_layout_parallax_chat_and_mobile(tmp_path: Path) -> None:
    """Verify AI Coach hero, robot parallax, 4 prompt cards, chat composer, and mobile layout."""
    db_path = tmp_path / "e2e_coach.db"
    init_database(db_path)

    bundle = validate_and_deduplicate_bundle(
        dataset_name="ESCO ICT + India IT Coach E2E",
        source_name="ESCO v1.2.1",
        source_url="https://esco.ec.europa.eu/",
        license_name="CC BY 4.0",
        version_tag="v1.2.1-coach-e2e",
        published_at="2025-12-01",
        raw_occupations=[
            {
                "occupation_code": "occ-ds",
                "isco_group": "2521",
                "nco_2015_code": "2521.0101",
                "title": "Data Scientist",
                "alt_labels": ["ML Analyst"],
                "description": "Python, SQL, Machine Learning and analytics pipelines.",
                "category_name": "Data Science",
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
                "description": "Python programming",
                "source_attribution": "ESCO",
            }
        ],
        raw_relations=[
            {"occupation_code": "occ-ds", "skill_code": "sk-py", "relation_type": "essential"},
        ],
        strict_mode=True,
    )
    res = stage_dataset_bundle(db_path, bundle)
    activate_dataset_version(db_path, res.dataset_version_id)

    user = register_user(
        db_path,
        username="aditi.coach",
        email="aditi@example.in",
        full_name="Aditi Verma",
        password="CoachPass2026",
    )
    upsert_user_career_profile(
        db_path,
        actor=user,
        target_user_id=user.id,
        target_category_name="Data Science",
        preferred_city="Bengaluru",
        remote_preference="hybrid",
        experience_level="fresher",
        weekly_study_hours=14,
        self_assessed_skills=["Python", "SQL", "Machine Learning"],
    )
    save_readiness_snapshot(
        db_path,
        actor=user,
        target_user_id=user.id,
        resume_id=None,
        occupation_id=1,
        readiness_score=78.0,
        required_cov=0.80,
        optional_cov=0.60,
        project_score=0.85,
        experience_score=0.70,
        completeness_score=0.85,
        explanation={"note": "e2e seed"},
    )

    port = _find_free_port()
    base_url = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["CAREERLENS_DB_PATH"] = str(db_path)
    env["CAREERLENS_UPLOADS_DIR"] = str(tmp_path / "uploads")
    env["CAREERLENS_BACKUPS_DIR"] = str(tmp_path / "backups")
    env["CAREERLENS_ENV"] = "testing"
    # Override any host .env key with placeholder so offline test mode stays deterministic
    env["GEMINI_API_KEY"] = "YOUR_API_KEY"

    proc = subprocess.Popen(  # noqa: S603 - fixed local Streamlit binary & args
        [
            sys.executable,
            "-m",
            "streamlit",
            "run",
            str(PROJECT_ROOT / "app.py"),
            "--server.address",
            "127.0.0.1",
            "--server.port",
            str(port),
            "--server.headless",
            "true",
            "--browser.gatherUsageStats",
            "false",
        ],
        cwd=str(PROJECT_ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.STDOUT,
    )

    try:
        _wait_for_server_ready(f"{base_url}/_stcore/health")
        console_errors: list[str] = []
        page_errors: list[str] = []

        with sync_playwright() as p:
            exe_override = _resolve_chromium_executable(p.chromium.executable_path)
            launch_kwargs: dict[str, object] = {
                "headless": True,
                "args": ["--proxy-bypass-list=127.0.0.1,localhost"],
            }
            if exe_override:
                launch_kwargs["executable_path"] = exe_override
            browser = p.chromium.launch(**launch_kwargs)  # type: ignore[arg-type]
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            page = context.new_page()
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
            )
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            page.goto(base_url, wait_until="networkidle")
            auth_frame = page.frame_locator('iframe[title*="careerlens_auth"]')
            auth_frame.locator("#login-identifier").wait_for(timeout=15000)
            auth_frame.locator("#login-identifier").fill("aditi.coach")
            auth_frame.locator("#login-password").fill("CoachPass2026")
            auth_frame.locator("#btn-sign-in").click()
            page.get_by_role("heading", name="Welcome back").wait_for(timeout=15000)

            # Open AI Career Coach
            page.get_by_role("link", name="AI Career Coach").click()
            coach_iframe = page.frame_locator('iframe[title*="careerlens_coach_stage"]')
            coach_iframe.get_by_role("heading", name="AI Career Coach").wait_for(timeout=15000)
            coach_iframe.get_by_text("Your intelligent career assistant").wait_for(timeout=10000)

            # Verify robot image rendered and "Gemini Connected" is NOT simulated offline
            assert coach_iframe.get_by_text("Gemini Connected").count() == 0
            robot_loaded = coach_iframe.locator(".robot-img").evaluate(
                "el => el.complete && el.naturalWidth > 0"
            )
            assert robot_loaded is True

            # Verify mouse parallax works cleanly inside hero stage
            stage_box = page.locator('iframe[title*="careerlens_coach_stage"]').bounding_box()
            assert stage_box is not None
            page.mouse.move(stage_box["x"] + stage_box["width"] * 0.8, stage_box["y"] + 40)
            page.wait_for_timeout(300)
            px_val = coach_iframe.locator(".icon-chart").evaluate(
                "el => getComputedStyle(el).getPropertyValue('--px')"
            )
            assert px_val.strip() not in {"", "0px", "0.00px"}

            # Verify removed clutter stays gone & context panel shows real data
            main_text = page.locator('[data-testid="stMainBlockContainer"]').inner_text()
            assert "MODULE 4" not in main_text
            assert "Privacy & AI Consent" not in main_text
            assert "Enable Gemini AI responses" not in main_text
            assert "Gemini Connected" not in main_text
            assert "Data Science" in main_text
            assert "78%" in main_text
            assert "Offline Summary Mode" in main_text

            def _send_via_composer(prompt_text: str) -> None:
                comp_frame = page.frame_locator('iframe[title*="careerlens_coach_composer"]')
                composer = comp_frame.get_by_placeholder("Ask me anything about your career...")
                composer.wait_for(timeout=15000)
                composer.fill(prompt_text)
                composer.press("Enter")
                page.get_by_text(prompt_text, exact=True).wait_for(timeout=15000)
                if page.locator(".cl-empty-box").count() > 0:
                    page.locator(".cl-empty-box").wait_for(state="detached", timeout=15000)
                page.locator('[data-testid="stApp"][data-test-script-state="notRunning"]').wait_for(
                    state="attached", timeout=15000
                )
                page.wait_for_timeout(250)

            def _click_new_chat_and_verify_empty() -> None:
                page.get_by_role("button", name="+ New Chat").click()
                page.get_by_text("New Conversation Started").wait_for(timeout=15000)
                page.locator('[data-testid="stApp"][data-test-script-state="notRunning"]').wait_for(
                    state="attached", timeout=15000
                )
                assert page.locator(".cl-bubble-text").count() == 0

            def _select_conversation(title_substr: str, expected_msg: str) -> None:
                conv_select = page.locator('[data-testid="stSelectbox"] input').first
                conv_select.click()
                page.get_by_role("option").filter(has_text=title_substr).first.click()
                page.get_by_text(expected_msg, exact=True).wait_for(timeout=15000)
                page.locator('[data-testid="stApp"][data-test-script-state="notRunning"]').wait_for(
                    state="attached", timeout=15000
                )

            # 1. Conversation A: suggested question card -> submit & persist
            page.get_by_role("button", name="Which career is right for me?").click()
            page.get_by_text("Local Workspace Summary (Not AI-Generated Output)").wait_for(
                timeout=15000
            )
            page.get_by_role("button", name="Copy").first.wait_for(timeout=10000)
            page.get_by_role("button", name="Regenerate").first.wait_for(timeout=10000)
            _send_via_composer("Mera resume kahan improve karun?")

            # 2. Click + New Chat (1st time) -> verify conversation B is empty
            _click_new_chat_and_verify_empty()
            assert page.get_by_text("Mera resume kahan improve karun?", exact=True).count() == 0

            # 3. Send a message in B -> verify auto-titled dropdown updates cleanly
            _send_via_composer("How do I prepare for backend interviews?")
            assert page.get_by_text("Mera resume kahan improve karun?", exact=True).count() == 0
            assert "How do I prepare for backend" in (
                page.locator('[data-testid="stSelectbox"] input').first.input_value()
            )

            # 4. Click + New Chat (2nd time!) -> verify conversation C is genuinely empty
            _click_new_chat_and_verify_empty()
            assert page.get_by_text("Mera resume kahan improve karun?", exact=True).count() == 0
            assert (
                page.get_by_text("How do I prepare for backend interviews?", exact=True).count()
                == 0
            )

            # 5. Send a message in C -> verify 3rd separate auto-titled conversation
            _send_via_composer("Build my SQL and FastAPI portfolio roadmap")
            assert "Build my SQL" in (
                page.locator('[data-testid="stSelectbox"] input').first.input_value()
            )

            # 6-8. Switch cleanly between A, B, and C without mixing messages
            _select_conversation(
                "Which career is right for me?", "Mera resume kahan improve karun?"
            )
            assert (
                page.get_by_text("How do I prepare for backend interviews?", exact=True).count()
                == 0
            )
            assert (
                page.get_by_text("Build my SQL and FastAPI portfolio roadmap", exact=True).count()
                == 0
            )

            _select_conversation(
                "How do I prepare for backend interviews?",
                "How do I prepare for backend interviews?",
            )
            assert page.get_by_text("Mera resume kahan improve karun?", exact=True).count() == 0
            assert (
                page.get_by_text("Build my SQL and FastAPI portfolio roadmap", exact=True).count()
                == 0
            )

            _select_conversation(
                "Build my SQL and FastAPI portfolio roadmap",
                "Build my SQL and FastAPI portfolio roadmap",
            )
            assert page.get_by_text("Mera resume kahan improve karun?", exact=True).count() == 0
            assert (
                page.get_by_text("How do I prepare for backend interviews?", exact=True).count()
                == 0
            )

            # 9. Reload app (fresh session), sign back in, and verify all 3 persist
            page.goto(base_url, wait_until="networkidle")
            auth_reload = page.frame_locator('iframe[title*="careerlens_auth"]')
            auth_reload.locator("#cl-boot-splash").wait_for(state="hidden", timeout=15000)
            auth_reload.locator("#login-identifier").wait_for(timeout=15000)
            auth_reload.locator("#login-identifier").fill("aditi.coach")
            auth_reload.locator("#login-password").fill("CoachPass2026")
            auth_reload.locator("#btn-sign-in").click()
            page.get_by_role("heading", name="Welcome back").wait_for(timeout=15000)
            page.get_by_role("link", name="AI Career Coach").click()
            page.get_by_text("Build my SQL and FastAPI portfolio roadmap", exact=True).wait_for(
                timeout=15000
            )
            _select_conversation(
                "How do I prepare for backend interviews?",
                "How do I prepare for backend interviews?",
            )
            _select_conversation(
                "Which career is right for me?", "Mera resume kahan improve karun?"
            )

            # 10. Mobile 375x812 responsiveness + repeated New Chat + switching verification
            page.set_viewport_size({"width": 375, "height": 812})
            page.wait_for_timeout(400)
            assert (
                page.evaluate("document.documentElement.scrollWidth > window.innerWidth") is False
            )
            _click_new_chat_and_verify_empty()
            _send_via_composer("Mobile thread one python check")
            _click_new_chat_and_verify_empty()
            _send_via_composer("Mobile thread two sql check")
            _select_conversation(
                "Mobile thread one python check", "Mobile thread one python check"
            )
            _select_conversation(
                "Mobile thread two sql check", "Mobile thread two sql check"
            )
            assert (
                page.evaluate("document.documentElement.scrollWidth > window.innerWidth") is False
            )
            assert console_errors == []
            assert page_errors == []

            context.close()
            browser.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
