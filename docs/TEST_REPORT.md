# CareerLens AI — Verification & Test Report

## Verification Suite Structure (`89` Tests Across 4 Tiers — `90%` Source Coverage)

Run commands:
```powershell
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\python.exe -m pytest -v --tb=short --cov=src --cov-report=term-missing
```

Latest verified result (run after final Resume & Skills Intelligence upgrade edits):
- **Ruff Lint:** `All checks passed!` (`0` errors)
- **Pytest:** `89 passed in 390.47s (0:06:30)` (`0` failed, `0` skipped)
- **Statement Coverage:** `90%` across `6,058` statements in `src/`

### 1. Automated Suite Breakdown
- **Browser E2E (`tests/e2e/`, `6` tests in real headless Chromium):**
  - `test_ui_coach_gemini_playwright.py`: Redesigned AI Career Coach layout, floating 3D robot hero (`coach_stage`) & mouse parallax, zero fake `"Gemini Connected"` check, 4 suggested prompt cards, Copy/Regenerate, rounded `"Ask me anything about your career..."` multi-turn composer, right Context Panel, and mobile `375x812` zero-overflow check.
  - `test_ui_task1_playwright.py`: Unified full-viewport `"Discover. Plan. Grow."` two-panel light SaaS login, hidden guest sidebar check, password visibility toggle, registration with Terms acknowledgment, desktop (`1440x900`), tablet (`768x1024`), and mobile (`375x812`) zero-overflow checks, sign out.
  - `test_ui_task2_playwright.py`: Resume upload & analysis, Career Recommendations, Skill Gap breakdown, Indian IT Job Search unconfigured fallback.
  - `test_ui_task3_playwright.py`: Analytics Plotly plots, Explorer, Docs, standard-user Admin RBAC exclusion, unified automatic DB role-based Admin login redirect, Admin SQLite backup creation & mobile zero-overflow check.
  - `test_ui_phase6_playwright.py`: Career Profile & Self-Assessment, `@st.fragment` Learning Roadmap generate/save/complete, and Knowledge Graph rendering.
  - `test_ui_phase7_portals_playwright.py`: Unified login role-based redirection (`ADMIN` vs `USER`), manual pending account blocking, Admin approval queue unlock, Admin Analytics navigation, and mobile zero-overflow check.
- **Integration & Streamlit `AppTest` (`tests/integration/`, `36` tests):**
  - `test_ai_career_coach_gemini.py`: `google-genai` SDK `models.list` & `generateContent` verification, streaming responses, invalid key (`401`), unsupported model (`404`), quota/rate limit (`429`), timeout & empty handling, consent revocation, non-destructive `ai_coach_messages` migration, multi-conversation rename/delete/regenerate IDOR isolation, and Admin AI Monitor RBAC.
  - `test_database_schema.py`: `30`-table SQLite DDL, WAL mode, FK enforcement, CHECK & UNIQUE guards, audit preservation across cascade deletion.
  - `test_dataset_ingestion.py`: ISCO ICT allowlist validation, deduplication, staged-to-active lifecycle, live ESCO `v1.2.1` 18-category coverage.
  - `test_job_manager.py`: Cache hit/expiry, cross-provider dedup, quota guard, error/unconfigured fallbacks, salary verification gate.
  - `test_matching_pipeline.py`, `test_profile_and_roadmap_repos.py`, `test_repositories.py`: Live `88`-role persona matching benchmark, roadmap persistence & progress preservation, IDOR guards, taxonomy quality queries.
  - `test_phase6_complete_intelligence.py`: Readiness score, priority engine, comparison table, resume improvement coach, Gemini AI Coach (`httpx.MockTransport` + fallback), interview prep, job tracking & `AppTest` E2E.
  - `test_phase7_portals_and_admin.py`: Unified role-based auth isolation, pending/rejected/suspended enforcement, last-admin protection, TOTP MFA lifecycle, single-use hashed recovery tokens, non-admin RBAC denial across all admin endpoints/views, `manage_local_accounts.py` CLI provisioning & reset, taxonomy CRUD cache invalidation, privacy-safe monitoring & session inactivity timeout.
  - `test_phase8_analytics_lab.py`: Advanced Analytics Lab math reconciliation (`55/20/25` waterfall), empty states, heatmap/Sankey/timeline/sunburst/treemap/India map/3D explorer, all 5 tabs (`Career Overview`, `Skill Intelligence`, `Career Path Explorer`, `Learning Progress`, `Market Intelligence`), filters, and cross-user isolation.
  - `test_streamlit_auth_and_dashboard.py`, `test_streamlit_task2_views.py`, `test_streamlit_task3_views.py`, `test_streamlit_phase6_flows.py`: Full multi-page Streamlit `AppTest` flows.
- **Security (`tests/security/test_auth_audit_and_backup.py`, `7` tests):**
  - Argon2id hashing, password policy, signup privilege-escalation prevention, 5-attempt lockout, SQLi probes, RBAC/IDOR enforcement, secret log redaction, backup tamper detection & CLI restore.
- **Unit (`tests/unit/`, `40` tests):**
  - `test_resume_intelligence_upgrade.py`, `test_assessment_and_jobsforce.py`, `test_tfidf_validation_and_roadmap.py`, `test_skill_extractor.py`, `test_analytics_charts.py`, `test_config_and_logging.py`, `test_job_providers.py`, `test_ui_components.py`, `test_upload_and_resume_parser.py`, `test_scaffold.py`.

### 2. Known External Dependencies (`BLOCKED` Live Calls Without User Keys)
- **Live Adzuna India & Jooble India:** Require user credentials in `.env` / `.streamlit/secrets.toml` (tested via `httpx.MockTransport`; zero-key `JobsForce India` & `Remotive` active out of the box).
- **Live Google Gemini API (`GEMINI_API_KEY`):** Requires user key (tested via `httpx.MockTransport` and honest `Local Workspace Summary` fallback).
- **Automated Outbound Email Dispatch (SMTP):** Not configured in local deployment; password recovery uses admin-issued single-use SHA-256 hashed tokens cleanly.
