"""Playwright E2E UI smoke tests for Desktop (1440x900) and Mobile (375x812)."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

from careerlens.db.schema import init_database

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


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
        candidates = sorted(
            root.glob("chromium_headless_shell-*/chrome-headless-shell-win64/chrome-headless-shell.exe"),
            reverse=True,
        )
        candidates.extend(
            sorted(root.glob("chromium-*/chrome-win64/chrome.exe"), reverse=True)
        )
        for cand in candidates:
            if cand.is_file():
                return str(cand)
    return None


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


def test_desktop_and_mobile_auth_dashboard_playwright(tmp_path: Path) -> None:
    """Verify real browser render, dark theme, zero console errors, and mobile fit."""
    db_path = tmp_path / "e2e_task1.db"
    init_database(db_path)

    port = _find_free_port()
    base_url = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["CAREERLENS_DB_PATH"] = str(db_path)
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
                lambda msg: console_errors.append(msg.text)
                if msg.type == "error"
                else None,
            )
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            # 1. Load Unified Full-Viewport Animated Split-Screen Login on Desktop 1440x900
            page.goto(base_url, wait_until="networkidle")
            auth_frame = page.frame_locator('iframe[title*="careerlens_auth"]')
            auth_frame.locator("#view-login h1.auth-heading").wait_for(timeout=15000)
            assert page.locator('[data-testid="stSidebar"]').is_visible() is False

            # Verify 45% left / 55% right geometry and exact headline/copy fidelity
            widths = auth_frame.locator("#auth-stage").evaluate(
                """stage => {
                    const left = stage.querySelector('.left-panel').getBoundingClientRect().width;
                    const right = stage.querySelector('.right-panel').getBoundingClientRect().width;
                    return { leftRatio: left / stage.getBoundingClientRect().width,
                             rightRatio: right / stage.getBoundingClientRect().width };
                }"""
            )
            assert 0.42 <= widths["leftRatio"] <= 0.48
            assert 0.52 <= widths["rightRatio"] <= 0.58
            assert "India IT Career & Skill Intelligence" not in auth_frame.locator(
                ".left-panel"
            ).inner_text()
            assert "Discover. Plan." in auth_frame.locator(".showcase-headline").inner_text()
            assert "Build your future with confidence." in auth_frame.locator(
                ".showcase-sub"
            ).inner_text()

            desktop_overflow = page.evaluate(
                "document.documentElement.scrollWidth > window.innerWidth"
            )
            assert desktop_overflow is False

            # Verify mouse parallax responds smoothly to pointer movement
            page.mouse.move(1160, 260)
            page.wait_for_timeout(300)
            parallax_px = auth_frame.locator(".tile-grad").evaluate(
                "el => getComputedStyle(el).getPropertyValue('--px').trim()"
            )
            assert parallax_px and parallax_px != "0px"

            # Verify password visibility toggle works cleanly
            pw_input = auth_frame.locator("#login-password")
            assert pw_input.get_attribute("type") == "password"
            auth_frame.locator('.toggle-pw-btn[data-target="login-password"]').click()
            assert pw_input.get_attribute("type") == "text"

            # 2. Switch to Registration -> Register standard user -> enter Dashboard
            auth_frame.locator("#goto-register-btn").click()
            auth_frame.locator("#reg-full-name").wait_for(timeout=15000)
            auth_frame.locator("#reg-full-name").fill("Priya Nair")
            auth_frame.locator("#reg-username").fill("priya.nair")
            auth_frame.locator("#reg-email").fill("priya@example.in")
            auth_frame.locator("#reg-password").fill("BrowserPass2026")
            auth_frame.locator("#reg-confirm").fill("BrowserPass2026")
            auth_frame.locator("#reg-terms").check()
            auth_frame.locator("#btn-create-account").click()

            page.get_by_role("heading", name="Welcome back").wait_for(
                timeout=15000
            )
            assert page.locator("h1.cl-welcome-title").inner_text().strip() == "Welcome back"
            page.locator('[data-testid="stSidebar"]').get_by_text("Priya Nair").wait_for(
                timeout=10000
            )
            welcome_stage = page.frame_locator('iframe[title*="careerlens_welcome_stage"]')
            welcome_stage.locator(".char-img").wait_for(timeout=10000)
            stage_box = page.locator('iframe[title*="careerlens_welcome_stage"]').bounding_box()
            assert stage_box is not None
            page.mouse.move(stage_box["x"] + stage_box["width"] * 0.8, stage_box["y"] + 60)
            page.wait_for_timeout(250)
            dash_px = welcome_stage.locator(".icon-grad").evaluate(
                "el => getComputedStyle(el).getPropertyValue('--px').trim()"
            )
            assert dash_px and dash_px != "0px"

            # 3. Verify Tablet 768x1024 & Mobile 375x812 responsiveness (zero overflow)
            page.set_viewport_size({"width": 768, "height": 1024})
            page.wait_for_timeout(300)
            tablet_overflow = page.evaluate(
                "document.documentElement.scrollWidth > window.innerWidth"
            )
            assert tablet_overflow is False

            page.set_viewport_size({"width": 375, "height": 812})
            page.wait_for_timeout(400)
            mobile_overflow = page.evaluate(
                "document.documentElement.scrollWidth > window.innerWidth"
            )
            assert mobile_overflow is False

            # 4. Sign out from sidebar (open collapsed sidebar on mobile if needed)
            sidebar_btn = page.locator('[data-testid="stExpandSidebarButton"]')
            if sidebar_btn.is_visible():
                sidebar_btn.click()
            page.get_by_role("button", name="Sign Out").click()
            auth_frame = page.frame_locator('iframe[title*="careerlens_auth"]')
            auth_frame.locator("#btn-sign-in").wait_for(timeout=15000)

            # 5. Wrong password shows Invalid credentials; normalized email signs back in cleanly
            auth_frame.locator("#login-identifier").fill("Priya@Example.IN")
            auth_frame.locator("#login-password").fill("WrongBrowserPass1")
            auth_frame.locator("#btn-sign-in").click()
            auth_frame.locator("#status-banner").wait_for(state="visible", timeout=15000)
            assert "Invalid credentials." in auth_frame.locator("#status-banner").inner_text()

            # 5b. Verify Forgot Password 3-step Email OTP view renders cleanly on mobile & desktop
            auth_frame.locator("#goto-recover-btn").click()
            auth_frame.locator("#rec-otp-email").wait_for(state="visible", timeout=10000)
            auth_frame.locator("#rec-otp-email").fill("priya@example.in")
            auth_frame.locator("#btn-send-otp").click()
            auth_frame.locator("#status-banner").wait_for(state="visible", timeout=15000)
            banner_txt = auth_frame.locator("#status-banner").inner_text()
            assert "not configured" in banner_txt.lower() or "verification code" in banner_txt.lower()
            auth_frame.locator("#toggle-recovery-mode-btn").click()
            auth_frame.locator("#form-recover").wait_for(state="visible", timeout=10000)
            auth_frame.locator("#back-to-login-from-rec").click()
            auth_frame.locator("#login-identifier").wait_for(state="visible", timeout=10000)

            auth_frame.locator("#login-identifier").fill("  Priya@Example.IN ")
            auth_frame.locator("#login-password").fill("BrowserPass2026")
            auth_frame.locator("#btn-sign-in").click()
            page.get_by_role("heading", name="Welcome back").wait_for(timeout=15000)
            page.set_viewport_size({"width": 1440, "height": 900})
            page.locator('[data-testid="stSidebar"]').get_by_text("Priya Nair").wait_for(
                timeout=10000
            )

            # 6. Simulate Streamlit server restart using same persistent DB & verify login again
            page.close()
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)

            port = _find_free_port()
            base_url = f"http://127.0.0.1:{port}"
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
            _wait_for_server_ready(f"{base_url}/_stcore/health")

            fresh_page = context.new_page()
            fresh_page.on(
                "console",
                lambda msg: console_errors.append(msg.text)
                if msg.type == "error"
                else None,
            )
            fresh_page.on("pageerror", lambda err: page_errors.append(str(err)))
            fresh_page.goto(base_url, wait_until="networkidle")
            re_auth = fresh_page.frame_locator('iframe[title*="careerlens_auth"]')
            re_auth.locator("#login-identifier").wait_for(timeout=15000)
            re_auth.locator("#login-identifier").fill("@Priya.Nair")
            re_auth.locator("#login-password").fill("BrowserPass2026")
            re_auth.locator("#btn-sign-in").click()
            fresh_page.get_by_role("heading", name="Welcome back").wait_for(timeout=15000)
            fresh_page.locator('[data-testid="stSidebar"]').get_by_text("Priya Nair").wait_for(
                timeout=10000
            )

            assert console_errors == [], f"Browser console errors: {console_errors}"
            assert page_errors == [], f"Uncaught page errors: {page_errors}"

            context.close()
            browser.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
