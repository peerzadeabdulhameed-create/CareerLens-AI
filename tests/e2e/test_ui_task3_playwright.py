"""Playwright E2E tests for Modules 8-13 (Analytics, Explorer, Privacy, Docs & Admin RBAC)."""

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


def test_task3_full_navigation_admin_rbac_and_mobile_playwright(tmp_path: Path) -> None:
    """Verify Explorer, Analytics, Privacy, Docs, Admin RBAC hide/show, and 375px layout."""
    db_path = tmp_path / "e2e_task3.db"
    init_database(db_path)

    bundle = validate_and_deduplicate_bundle(
        dataset_name="ESCO ICT + India IT Task3 E2E",
        source_name="ESCO v1.2.1",
        source_url="https://esco.ec.europa.eu/",
        license_name="CC BY 4.0",
        version_tag="v1.2.1-t3-e2e",
        published_at="2025-12-01",
        raw_occupations=[
            {
                "occupation_code": "occ-py",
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
            }
        ],
        raw_relations=[
            {"occupation_code": "occ-py", "skill_code": "sk-py", "relation_type": "essential"},
        ],
        strict_mode=True,
    )
    res_ing = stage_dataset_bundle(db_path, bundle)
    activate_dataset_version(db_path, res_ing.dataset_version_id)

    register_user(
        db_path,
        username="std.user",
        email="std@example.in",
        full_name="Standard Candidate",
        password="StdUserPass2026",
    )
    register_user(
        db_path,
        username="sys.admin",
        email="admin@example.in",
        full_name="System Admin",
        password="AdminPass2026",
        role="admin",
        allow_admin_creation=True,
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

            # 1. Sign in as standard user -> verify automatic User Portal & zero Admin links
            page.goto(base_url, wait_until="networkidle")
            auth_frame = page.frame_locator('iframe[title*="careerlens_auth"]')
            auth_frame.locator("#login-identifier").wait_for(timeout=15000)
            auth_frame.locator("#login-identifier").fill("std.user")
            auth_frame.locator("#login-password").fill("StdUserPass2026")
            auth_frame.locator("#btn-sign-in").click()
            page.get_by_role("heading", name="Welcome back").wait_for(
                timeout=15000
            )
            page.locator('[data-testid="stSidebar"]').get_by_text("Standard Candidate").wait_for(
                timeout=10000
            )
            assert page.get_by_role("link", name="Admin Dashboard").count() == 0

            # 2. Browse Analytics (Plotly taxonomy chart), Explorer, Privacy & Docs
            page.get_by_role("link", name="Career Analytics").click()
            page.get_by_role("heading", name="Career Analytics & Interactive Graphs").wait_for(
                timeout=15000
            )
            page.get_by_role("tab", name="Career Overview").click()
            page.locator(".js-plotly-plot >> visible=true").first.wait_for(timeout=15000)

            page.get_by_role("link", name="Data Explorer").click()
            page.get_by_role("heading", name="India IT Reference Data Explorer").wait_for(
                timeout=15000
            )
            page.get_by_text("Reference Taxonomy (Not Job Listings)").wait_for(timeout=10000)

            page.get_by_role("link", name="Settings & Privacy").click()
            page.get_by_role("heading", name="Settings & Privacy").wait_for(timeout=15000)
            page.get_by_role("tab", name="Privacy & Data Export").click()
            page.get_by_text("Transparency Pledge").wait_for(timeout=10000)

            page.get_by_role("link", name="Documentation").click()
            page.get_by_role(
                "heading", name="CareerLens AI Documentation & Methodology"
            ).wait_for(timeout=15000)

            # 3. Sign out & log in via unified Sign In as admin -> auto-redirect Admin Dashboard
            page.get_by_role("button", name="Sign Out").click()
            auth_frame = page.frame_locator('iframe[title*="careerlens_auth"]')
            auth_frame.locator("#login-identifier").wait_for(timeout=15000)
            auth_frame.locator("#login-identifier").fill("sys.admin")
            auth_frame.locator("#login-password").fill("AdminPass2026")
            auth_frame.locator("#btn-sign-in").click()
            page.get_by_role("heading", name="Administrator Dashboard & Audit Telemetry").wait_for(
                timeout=15000
            )

            page.get_by_role("link", name="Data Management").click()
            page.get_by_role("heading", name="Data Management, Cache & Verified Backups").wait_for(
                timeout=15000
            )
            tab_bk = page.get_by_role("tab", name="SQLite Backup & Restore")
            tab_bk.wait_for(state="visible", timeout=15000)
            tab_bk.click()
            backup_btn = page.get_by_role("button", name="Create Verified Backup Snapshot")
            backup_btn.wait_for(state="visible", timeout=15000)
            backup_btn.click()
            page.get_by_text("Created & verified snapshot").wait_for(timeout=15000)

            # 4. Check mobile 375x812 overflow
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
