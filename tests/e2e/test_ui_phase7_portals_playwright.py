"""Playwright E2E test for Phase 7 Separate Portals, Approval Workflow & Admin System."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

from careerlens.db.admin_ops import update_system_setting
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


def test_phase7_dual_portals_approval_and_admin_workflow_playwright(tmp_path: Path) -> None:
    """Verify separate User/Admin logins, manual approval queue & admin pages in Chromium."""
    db_path = tmp_path / "e2e_phase7.db"
    init_database(db_path)

    admin = register_user(
        db_path,
        username="portal.admin",
        email="portal.admin@example.in",
        full_name="Portal Admin",
        password="AdminStrong2026",
        role="admin",
        allow_admin_creation=True,
    )
    update_system_setting(
        db_path,
        actor=admin,
        setting_key="require_manual_user_approval",
        setting_value="1",
    )

    port = _find_free_port()
    base_url = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["CAREERLENS_DB_PATH"] = str(db_path)
    env["CAREERLENS_UPLOADS_DIR"] = str(tmp_path / "uploads")
    env["CAREERLENS_BACKUPS_DIR"] = str(tmp_path / "backups")
    env["CAREERLENS_ENV"] = "testing"

    proc = subprocess.Popen(  # noqa: S603 - local fixed Streamlit runner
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

            # 1. User registers while manual approval is ON -> receives Pending notice cleanly
            page.goto(base_url, wait_until="networkidle")
            auth_frame = page.frame_locator('iframe[title*="careerlens_auth"]')
            auth_frame.locator("#goto-register-btn").click()
            auth_frame.locator("#reg-full-name").wait_for(timeout=15000)
            auth_frame.locator("#reg-full-name").fill("Neha Verma")
            auth_frame.locator("#reg-username").fill("neha.verma")
            auth_frame.locator("#reg-email").fill("neha@example.in")
            auth_frame.locator("#reg-password").fill("NehaStrong2026")
            auth_frame.locator("#reg-confirm").fill("NehaStrong2026")
            auth_frame.locator("#reg-terms").check()
            auth_frame.locator("#btn-create-account").click()
            auth_frame.locator("#status-banner").get_by_text(
                "Pending Administrator Approval"
            ).wait_for(timeout=15000)

            # 2. On unified login -> pending user MUST be blocked with clear status
            auth_frame.locator("#login-identifier").wait_for(timeout=15000)
            auth_frame.locator("#login-identifier").fill("neha.verma")
            auth_frame.locator("#login-password").fill("NehaStrong2026")
            auth_frame.locator("#btn-sign-in").click()
            auth_frame.locator("#status-banner").get_by_text(
                "Account Pending Approval"
            ).wait_for(timeout=15000)

            # 3. Admin signs into unified login -> auto-redirect to Admin Dashboard -> approves Neha
            auth_frame.locator("#login-identifier").fill("portal.admin")
            auth_frame.locator("#login-password").fill("AdminStrong2026")
            auth_frame.locator("#btn-sign-in").click()
            page.get_by_role("heading", name="Administrator Dashboard & Audit Telemetry").wait_for(
                timeout=15000
            )
            assert page.get_by_role("link", name="Dashboard", exact=True).count() == 0

            page.get_by_role("link", name="Approval Queue").click()
            page.get_by_role(
                "heading", name="Account Approval Queue & Registration Review"
            ).wait_for(timeout=15000)
            page.get_by_role("button", name="Approve @neha.verma").click()
            page.get_by_text("Approved @neha.verma cleanly.").wait_for(timeout=15000)

            page.get_by_role("link", name="Admin Analytics").click()
            page.get_by_role("heading", name="Platform Administration Analytics").wait_for(
                timeout=15000
            )

            # 4. Admin signs out -> Approved Neha signs in -> auto-redirect to User Dashboard
            page.get_by_role("button", name="Sign Out").click()
            auth_frame = page.frame_locator('iframe[title*="careerlens_auth"]')
            auth_frame.locator("#login-identifier").wait_for(timeout=15000)
            auth_frame.locator("#login-identifier").fill("neha@example.in")
            auth_frame.locator("#login-password").fill("NehaStrong2026")
            auth_frame.locator("#btn-sign-in").click()
            page.get_by_role("heading", name="Welcome back").wait_for(timeout=15000)
            page.locator('[data-testid="stSidebar"]').get_by_text("Neha Verma").wait_for(
                timeout=10000
            )
            assert page.get_by_role("link", name="Admin Dashboard").count() == 0

            # Mobile fit check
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
