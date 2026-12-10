"""Playwright E2E test for Modules 3-7: upload resume, recommendations, job search fallback."""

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
from careerlens.db.schema import init_database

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


def test_task2_resume_upload_career_gap_and_job_search_playwright(tmp_path: Path) -> None:
    """Verify full browser journey across Resume Upload, Recommendations/Gap, and Job Search."""
    db_path = tmp_path / "e2e_task2.db"
    init_database(db_path)

    bundle = validate_and_deduplicate_bundle(
        dataset_name="ESCO ICT + India IT E2E",
        source_name="ESCO v1.2.1",
        source_url="https://esco.ec.europa.eu/",
        license_name="CC BY 4.0",
        version_tag="v1.2.1-e2e",
        published_at="2025-12-01",
        raw_occupations=[
            {
                "occupation_code": "occ-py-e2e",
                "isco_group": "2512",
                "nco_2015_code": "2512.0101",
                "title": "Python Backend Developer",
                "alt_labels": ["Backend Developer"],
                "description": "Python FastAPI and PostgreSQL web APIs.",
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
                "description": "PostgreSQL database",
                "source_attribution": "ESCO",
            },
        ],
        raw_relations=[
            {"occupation_code": "occ-py-e2e", "skill_code": "sk-py", "relation_type": "essential"},
            {"occupation_code": "occ-py-e2e", "skill_code": "sk-pg", "relation_type": "optional"},
        ],
        strict_mode=True,
    )
    res_ing = stage_dataset_bundle(db_path, bundle)
    activate_dataset_version(db_path, res_ing.dataset_version_id)

    resume_file = tmp_path / "kabir_resume.txt"
    resume_file.write_text(
        "Kabir Verma\nEducation: B.Tech CSE\n"
        "Skills: Python, FastAPI, PostgreSQL\n"
        "Experience: 2 years building Python backend REST APIs.",
        encoding="utf-8",
    )

    port = _find_free_port()
    base_url = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["CAREERLENS_DB_PATH"] = str(db_path)
    env["CAREERLENS_UPLOADS_DIR"] = str(tmp_path / "uploads")
    env["CAREERLENS_ENV"] = "testing"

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

            # 1. Register and enter workspace
            page.goto(base_url, wait_until="networkidle")
            auth_frame = page.frame_locator('iframe[title*="careerlens_auth"]')
            auth_frame.locator("#goto-register-btn").click()
            auth_frame.locator("#reg-full-name").wait_for(timeout=15000)
            auth_frame.locator("#reg-full-name").fill("Kabir Verma")
            auth_frame.locator("#reg-username").fill("kabir.v")
            auth_frame.locator("#reg-email").fill("kabir@example.in")
            auth_frame.locator("#reg-password").fill("KabirPass2026")
            auth_frame.locator("#reg-confirm").fill("KabirPass2026")
            auth_frame.locator("#reg-terms").check()
            auth_frame.locator("#btn-create-account").click()
            page.get_by_role("heading", name="Welcome back").wait_for(timeout=15000)
            page.locator('[data-testid="stSidebar"]').get_by_text("Kabir Verma").wait_for(
                timeout=10000
            )

            # 2. Navigate to Resume & Skills -> Upload .txt resume -> Analyze
            page.get_by_role("link", name="Resume & Skills").click()
            page.get_by_role("heading", name="Resume & Skills").wait_for(
                timeout=15000
            )
            page.locator('input[type="file"]').set_input_files(str(resume_file))
            page.locator('[data-testid="stFileUploader"]').get_by_text(
                "kabir_resume.txt"
            ).wait_for(state="visible", timeout=15000)
            page.locator(
                '[data-testid="stApp"][data-test-script-state="notRunning"]'
            ).wait_for(state="attached", timeout=15000)
            analyze_btn = page.get_by_role("button", name="Analyze Resume")
            analyze_btn.wait_for(state="visible", timeout=10000)
            analyze_btn.click()
            page.get_by_text("Analyzed kabir_resume.txt").wait_for(timeout=25000)

            # 3. Navigate to Career & Skill Gap -> inspect Ranked & Gap tabs
            page.get_by_role("link", name="Career & Skill Gap").click()
            page.get_by_role(
                "heading", name="IT Career Recommendations & Skill Gap Analysis"
            ).wait_for(timeout=15000)
            page.get_by_text("Python Backend Developer").first.wait_for(timeout=10000)
            page.get_by_role("tab", name="Side-by-Side Skill Gap Analysis").click()
            page.get_by_text("Already Matched Skills").wait_for(timeout=10000)

            # 4. Navigate to Jobs -> verify live verified feeds or honest fallback
            page.get_by_role("link", name="Jobs", exact=True).click()
            page.get_by_role("heading", name="Indian IT Job Search").wait_for(timeout=15000)
            page.get_by_role("button", name="Search Jobs").click()
            page.locator(
                '[data-testid="stApp"][data-test-script-state="notRunning"]'
            ).wait_for(state="attached", timeout=30000)
            verified_loc = page.get_by_text("Verified Sources:")
            empty_loc = page.get_by_text("No matching vacancies found right now.")
            fallback_loc = page.get_by_text(
                "Live job search is temporarily unavailable. Please try again later."
            )
            verified_loc.or_(empty_loc).or_(fallback_loc).first.wait_for(timeout=15000)

            # 5. Check mobile viewport overflow on Job Search
            page.set_viewport_size({"width": 375, "height": 812})
            page.wait_for_timeout(350)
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
