"""Playwright E2E test for Phase 6 Profile, Roadmap Progress & Career Knowledge Graph."""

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


def test_phase6_profile_roadmap_knowledge_graph_playwright(tmp_path: Path) -> None:
    """Verify full Chromium browser workflow across Profile, Roadmap, Knowledge Graph & Mobile."""
    db_path = tmp_path / "e2e_phase6.db"
    init_database(db_path)

    bundle = validate_and_deduplicate_bundle(
        dataset_name="ESCO ICT + India IT Phase6 E2E",
        source_name="ESCO v1.2.1",
        source_url="https://esco.ec.europa.eu/",
        license_name="CC BY 4.0",
        version_tag="v1.2.1-p6-e2e",
        published_at="2025-12-01",
        raw_occupations=[
            {
                "occupation_code": "occ-py",
                "isco_group": "2512",
                "nco_2015_code": "2512.01",
                "title": "Python Backend Developer",
                "alt_labels": ["Backend Engineer"],
                "description": "Python FastAPI and SQL services.",
                "category_name": "Python Development",
                "source_attribution": "ESCO",
            }
        ],
        raw_skills=[
            {
                "skill_code": "sk-py",
                "preferred_label": "Python",
                "skill_type": "tool_tech",
                "reuse_level": "sector-specific",
                "description": "Python programming",
                "source_attribution": "ESCO",
            },
            {
                "skill_code": "sk-sql",
                "preferred_label": "SQL",
                "skill_type": "knowledge",
                "reuse_level": "sector-specific",
                "description": "SQL databases",
                "source_attribution": "ESCO",
            },
        ],
        raw_relations=[
            {"occupation_code": "occ-py", "skill_code": "sk-py", "relation_type": "essential"},
            {"occupation_code": "occ-py", "skill_code": "sk-sql", "relation_type": "optional"},
        ],
        strict_mode=True,
    )
    res_ing = stage_dataset_bundle(db_path, bundle)
    activate_dataset_version(db_path, res_ing.dataset_version_id)

    register_user(
        db_path,
        username="arav.dev",
        email="arav@example.in",
        full_name="Arav Kulkarni",
        password="AravPass2026",
    )

    port = _find_free_port()
    base_url = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["CAREERLENS_DB_PATH"] = str(db_path)
    env["CAREERLENS_UPLOADS_DIR"] = str(tmp_path / "uploads")
    env["CAREERLENS_BACKUPS_DIR"] = str(tmp_path / "backups")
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

            # 1. Sign in cleanly
            page.goto(base_url, wait_until="networkidle")
            auth_frame = page.frame_locator('iframe[title*="careerlens_auth"]')
            auth_frame.locator("#login-identifier").wait_for(timeout=15000)
            auth_frame.locator("#login-identifier").fill("arav.dev")
            auth_frame.locator("#login-password").fill("AravPass2026")
            auth_frame.locator("#btn-sign-in").click()
            page.get_by_role("heading", name="Welcome back").wait_for(
                timeout=15000
            )
            page.locator('[data-testid="stSidebar"]').get_by_text("Arav Kulkarni").wait_for(
                timeout=10000
            )

            # 2. Navigate to Learning Roadmap -> save career goal -> generate roadmap
            page.get_by_role("link", name="Learning Roadmap").click()
            page.get_by_role(
                "heading", name="Career Profile, Learning Roadmap & Knowledge Graph"
            ).wait_for(timeout=15000)

            page.get_by_role("button", name="Save Career Profile").click()
            page.get_by_text("Career profile and self-assessment saved cleanly.").wait_for(
                timeout=15000
            )

            page.get_by_role("tab", name="Personalized Learning Roadmap").click()
            page.get_by_role("button", name="Generate / Refresh Roadmap").click()
            page.get_by_text("Saved 2 milestone(s)").wait_for(timeout=15000)

            # 3. Verify Interactive Career Knowledge Graph renders Plotly canvas
            page.get_by_role("tab", name="Interactive Career Knowledge Graph").click()
            page.locator(".js-plotly-plot >> visible=true").first.wait_for(timeout=15000)

            # 4. Return to Dashboard -> verify Learning Progress card rendered cleanly
            page.get_by_role("link", name="Dashboard").click()
            page.get_by_text("Learning Progress").first.wait_for(timeout=15000)

            # 5. Mobile 375x812 check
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
