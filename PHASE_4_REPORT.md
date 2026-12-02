# CareerLens AI — Phase 4: Job Provider Integrations & Caching Report

**Project Name:** CareerLens AI  
**Phase:** Phase 4 — Job API Integrations, Normalization, Caching, Dedup & Quota Telemetry  
**Date:** 2026-11-30  
**Target Directory:** `c:\Users\muaaz\Career Lens\careerlens_app\`  
**Verification Verdict:** `VERDICT: PASS` (`48/48` pytest tests passed, `ruff check .` `0` errors, `90%` total coverage; live zero-key Remotive HTTP + cache verified; live Adzuna/Jooble HTTP honestly `BLOCKED BY EXTERNAL DEPENDENCY` pending user API credentials)

---

## 1. Phase 4 Deliverables Status

| Phase 4 Deliverable | Status | Key Artifacts | Verification Evidence |
| :--- | :--- | :--- | :--- |
| Base Contracts, Error Hierarchy & Normalization Helpers | **IMPLEMENTED AND VERIFIED** | `src/careerlens/providers/base.py` | Verified city normalization, HTML stripping, `http(s)` URL XSS guard, `dedup_hash` canonicalization (`97%` coverage) |
| Adzuna India Provider Adapter (`category=it-jobs`) | **IMPLEMENTED AND VERIFIED (MOCKED HTTP) / BLOCKED LIVE** | `src/careerlens/providers/adzuna.py` | `httpx.MockTransport` verified IT filtering, predicted vs. verified INR salary gate, `429`/timeout/JSON/secret checks (`95%` coverage); live HTTP blocked without user keys |
| Jooble India Provider Adapter (`in.jooble.org`) | **IMPLEMENTED AND VERIFIED (MOCKED HTTP) / BLOCKED LIVE** | `src/careerlens/providers/jooble.py` | `httpx.MockTransport` verified `POST` payload, IT keyword anchoring, secret redaction, free-text salary suppression (`85%` coverage); live HTTP blocked without user key |
| Remotive Zero-Key Remote Provider Adapter | **IMPLEMENTED AND VERIFIED LIVE** | `src/careerlens/providers/remotive.py` | Verified both via `httpx.MockTransport` (`82%` coverage) and live HTTPS against `remotive.com/api/remote-jobs` with IT category & India-eligibility filtering |
| `JobSearchManager`, SQLite Caching, Dedup & Telemetry | **IMPLEMENTED AND VERIFIED** | `src/careerlens/providers/manager.py` | Verified SQLite TTL cache, `dedup_hash` dedup, daily quota guard, fallback modes, analytics & telemetry (`91%` coverage) |
| Phase 4 Unit & Integration Tests | **IMPLEMENTED AND VERIFIED** | `tests/unit/test_job_providers.py`, `tests/integration/test_job_manager.py` | `7` dedicated Phase 4 tests (`4` unit + `3` integration) passing inside `48/48` full suite |
| Live Job UI Wiring (Streamlit Pages) | **NOT IMPLEMENTED** | Deferred to Phase 5 per workflow | Begins after user approval |

---

## 2. Architecture & Data Integrity Guarantees

### 2.1 Strict Separation Between Taxonomy and Live Vacancies
- Live job listings persist strictly in `job_vacancies` and `job_search_cache` (`api_usage_log` stores call telemetry).
- The canonical ESCO occupation graph (`occupations`, `skills`, `occupation_skill_map`) is never modified or polluted by provider data (`test_caching_pagination_deduplication_and_salary_analytics` asserts `SELECT COUNT(*) FROM occupations` stays `0`).

### 2.2 Strict Verified-Salary Policy
1. **Adzuna India (`adzuna.py`):** Exposes numeric salaries (`salary_currency='INR'`, `salary_period='annual'`) **only** when `salary_is_predicted == 0` and at least one bound (`salary_min` / `salary_max`) is positive (`> 0`). Whenever `salary_is_predicted` is `1` or `None`, salary bounds and currency are suppressed (`None`, `salary_verified=False`).
2. **Jooble India (`jooble.py`) & Remotive (`remotive.py`):** Unparsed free-text or foreign currency strings (e.g., `"Competitive"`, `"$100k"`) are omitted (`salary_verified=False`, `salary_min=None`, `salary_max=None`).
3. **Analytics Summary (`get_vacancy_analytics_summary` in `manager.py`):** Queries aggregate salary statistics strictly with:
   `WHERE is_active = 1 AND expires_at > ? AND salary_verified = 1 AND salary_currency = 'INR' AND salary_period = 'annual'`.

### 2.3 Quota Guards & SQLite Caching (`manager.py`)
- **Daily Call Ceilings (`_DAILY_CALL_CAPS`):** Enforced per provider via UTC day prefix matching in `api_usage_log` (`COALESCE(error_code, '') != 'quota_guard'`):
  - `adzuna`: `240` calls/day
  - `jooble`: `95` calls/day
  - `remotive`: `4` calls/day (respecting Remotive's 24h-delayed public feed advisory)
- **TTL Policy:** Uses `settings.job_cache_ttl_seconds`, enforcing a minimum `21,600` seconds (`6` hours) TTL for `remotive`.
- **Canonical Cache Key:** `_compute_query_hash` hashes normalized `provider`, `keywords`, `location`, `category`, `page`, `results_per_page`, and `remote_only` with SHA-256.
- **No Fake Fallback Rows:** When API keys are absent and no remote supplement is requested, or when upstream providers fail without cached rows, `JobSearchManager.search_jobs` returns `status="unconfigured_fallback"` or `status="provider_error_fallback"` with empty `vacancies=()`.

---

## 3. Ten-Dimension Provider & Manager Verification Matrix

| # | Test Dimension | Implementation Behavior Verified | Evidence Source |
| :- | :--- | :--- | :--- |
| 1 | **Auth & Secret Redaction** | Unconfigured Adzuna/Jooble providers raise `ProviderNotConfiguredError`; `401`/`403` responses map to `ProviderResponseError`; HTTP exceptions scrub `app_id`, `app_key`, and `jooble_api_key` via `redact_sensitive_text` (`test_secret_key_456` / `jooble_secret_789` never leak). Zero-key `RemotiveRemoteProvider` runs without credentials. | `test_adzuna_provider_normalization_salary_gate_and_errors`, `test_jooble_provider_normalization_and_secret_scrubbing` |
| 2 | **Search** | `AdzunaIndiaProvider` issues `GET` to Adzuna India endpoint with `what`, `where`, `category="it-jobs"`; `JoobleIndiaProvider` sends JSON `POST` to `in.jooble.org/api/<key>` anchoring keywords with `"IT"` when needed; `JobSearchManager` orchestrates configured providers (`auto`, `adzuna`, `jooble`, `remotive`). | `test_job_providers.py`, `test_job_manager.py`, Live Remotive verification |
| 3 | **Filters** | `AdzunaIndiaProvider` forces `category="it-jobs"` and honors `remote_only`; `RemotiveRemoteProvider` maps CareerLens IT categories to Remotive slugs (`_CAREERLENS_TO_REMOTIVE_SLUG`), drops non-IT categories (`_ALLOWED_REMOTIVE_IT_CATEGORIES`), and drops non-India/non-Worldwide `candidate_required_location` entries; `list_cached_vacancies` filters by `city`, `remote_only`, and `verified_salary_only`. | `test_remotive_provider_filters_it_categories_and_india_eligibility`, `test_caching_pagination_deduplication_and_salary_analytics`, Live Remotive `keywords="Python"` check |
| 4 | **Pagination** | `JobSearchQuery(page=..., results_per_page=...)` passes `page`/`results_per_page` to Adzuna (`.../search/{page}`) and Jooble (`page`, `ResultOnPage`), slices Remotive's response (`[start:end]`), and caches per-page hashes cleanly (`page=1` cache hit does not shadow `page=2` fetch). | `test_caching_pagination_deduplication_and_salary_analytics` |
| 5 | **Details Normalization** | Maps every record to immutable `NormalizedVacancy` (`title`, `company_name`, `location_raw`, Indian `city`/`state`, `country`, `is_remote`, `category_tag`, HTML-stripped `description_snippet`, verified-only salary fields, `contract_type`, `posted_at`, `redirect_url`, `dedup_hash`, `raw_payload_hash`) plus provider attribution text/URL. | `test_job_providers.py`, Live Remotive `Q1_LIVE` output |
| 6 | **Rate Limits** | HTTP `429` maps to `ProviderRateLimitError` and logs `error_code="rate_limit"`. Daily caps (`_DAILY_CALL_CAPS`) block upstream execution cleanly (`remotive` blocked after 4 logged calls/day, triggering `provider_error_fallback`). | `test_adzuna_provider_normalization_salary_gate_and_errors`, `test_quota_guard_error_fallback_and_cache_expiration` |
| 7 | **Timeouts** | `httpx.TimeoutException` (`ReadTimeout`) maps to `ProviderTimeoutError` in all 3 adapters; `JobSearchManager` logs `error_code="timeout"` and falls back safely. | `test_adzuna_provider_normalization_salary_gate_and_errors`, `test_quota_guard_error_fallback_and_cache_expiration` |
| 8 | **Invalid Responses** | Rejects `401`/`403`/`503`, invalid/non-JSON bodies (`malformed JSON`), missing `results`/`jobs` keys, and non-`http(s)` links (e.g., `javascript:alert(1)` XSS URLs dropped before normalization). | `test_base_helpers_city_html_url_and_dedup`, `test_adzuna_provider_normalization_salary_gate_and_errors` |
| 9 | **Duplicate Detection** | `compute_vacancy_dedup_hash(title, company, location)` canonicalizes whitespace/casing into SHA-256; `deduplicate_vacancies` + SQLite `(provider_name, external_job_id)` / `dedup_hash` indexing eliminate cross-provider Adzuna + Jooble duplicates (`duplicates_removed == 1`). | `test_base_helpers_city_html_url_and_dedup`, `test_caching_pagination_deduplication_and_salary_analytics` |
| 10 | **Data Freshness** | Repeat identical queries serve from `job_search_cache` (`cache_hit=True`, `0` extra upstream HTTP calls, preserving original `fetched_at` — verified on both `status="cached"` results and `status="no_results"` hits). `clear_vacancy_cache(db_path, expired_only=True)` removes expired rows (`expires_at <= now_iso`) while retaining unexpired entries. | `test_caching_pagination_deduplication_and_salary_analytics`, `test_quota_guard_error_fallback_and_cache_expiration`, Live Remotive `Q1_CACHE` & `Q2_CACHE` |

---

## 4. Live External API & Sandbox Boundary Evidence

### 4.1 Live Zero-Key Remotive API Verification (`BypassSandbox: true`, Isolated Temp DB)
Executed against live `https://remotive.com/api/remote-jobs` via `JobSearchManager` (`provider_mode="remotive"`, unset `.env` keys -> `configured_providers: ('remotive',)`):

- **Query 1 Live (`category="Software Development"`, `keywords=""`, `results_per_page=5`, `remote_only=True`):**
  - `status`: `"live"`, `cache_hit`: `false`, `count`: `3`, `total_available`: `3`, `duplicates_removed`: `0`
  - `fetched_at`: `"2026-11-30T15:20:12+00:00"`
  - `attributions`: `[{"text": "Remote IT listings by Remotive (24h delayed feed)", "url": "https://remotive.com"}]`
  - Observed India-eligible IT vacancies returned:
    1. `Senior Data Engineer` — `Lemon.io` (`"LATAM, Europe, USA, Canada, APAC"`, `"data and analytics"`, `salary_verified: false`)
    2. `Senior React Full-stack Developer` — `Lemon.io` (`"LATAM, Europe, USA, Canada, APAC"`, `"software development"`, `salary_verified: false`)
    3. `Tier III Service Desk Engineer` — `Unio Digital` (`"Worldwide"`, `"information technology"`, `salary_verified: false`)
- **Query 1 Repeat (Cache Verification):**
  - `status`: `"cached"`, `cache_hit`: `true`, `count`: `3`, `fetched_at`: `"2026-11-30T15:20:12+00:00"` (`0` additional upstream HTTP calls).
- **Query 2 Live (`category="Software Development"`, `keywords="Python"`, `results_per_page=5`, `remote_only=False`):**
  - `status`: `"no_results"`, `cache_hit`: `false`, `count`: `0`, `total_available`: `0` (`"No matching Indian IT vacancies were returned for this query."`).
- **Query 2 Repeat (Empty Result Cache Verification):**
  - `status`: `"no_results"`, `cache_hit`: `true`, `count`: `0`, `total_available`: `0` (served cleanly from `job_search_cache`).
- **Observed Telemetry (`get_api_usage_summary`):**
  - `provider_name`: `"remotive"`, `total_calls`: `2`, `successful_calls`: `2`, `failed_calls`: `0`, `avg_latency_ms`: `627.5` (confirming cache hits generated zero extra upstream requests).
- **Observed Analytics (`get_vacancy_analytics_summary`):**
  - `total_active_vacancies`: `3`, `by_city`: `[{"city": "Remote (India-Eligible)", "vacancy_count": 3}]`, `by_provider`: `[{"provider_name": "remotive", "vacancy_count": 3}]`, `verified_salary_stats`: `null`.

### 4.2 Network-Restricted Sandbox Fallback Observation
When the identical script ran inside the default network-restricted sandbox (`BypassSandbox: false`), outbound HTTPS requests returned `HTTP 403` and `JobSearchManager` degraded cleanly to `status="provider_error_fallback"` with `status_message="External job provider unavailable (Remotive API returned error status HTTP 403.)."`, `failed_calls=4`, and `0` fabricated vacancies.

### 4.3 Live Adzuna India & Jooble India Status
- **Status:** `BLOCKED BY EXTERNAL DEPENDENCY` (live HTTP requests only).
- **Reason:** Neither `.env` nor `.streamlit/secrets.toml` contains user credentials for `ADZUNA_APP_ID` / `ADZUNA_APP_KEY` or `JOOBLE_API_KEY` (only `.env.example` / `secrets.toml.example` exist). Zero placeholder credentials are injected; all adapter request formatting, pagination, salary suppression, secret redaction, timeout, `429`, and invalid payload paths were verified offline via `httpx.MockTransport`.

---

## 5. Full Automated Lint, Test & Coverage Verification

Executed **after** the final code edit (`manager.py` `no_results` `cache_hit` flag fix):

```text
Command: Set-Location "c:\Users\muaaz\Career Lens\careerlens_app"; & ".\.venv\Scripts\ruff.exe" check .; & ".\.venv\Scripts\python.exe" -m pytest -v --tb=short --cov=src --cov-report=term-missing

All checks passed!
============================= test session starts =============================
platform win32 -- Python 3.12.10, pytest-9.2.0, pluggy-1.7.0 -- C:\Users\muaaz\Career Lens\careerlens_app\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\muaaz\Career Lens\careerlens_app
configfile: pyproject.toml
testpaths: tests
plugins: anyio-4.16.0, cov-7.1.0
collecting ... collected 48 items

tests/integration/test_database_schema.py       4 passed
tests/integration/test_dataset_ingestion.py     4 passed
tests/integration/test_job_manager.py           3 passed
tests/integration/test_matching_pipeline.py     3 passed
tests/integration/test_repositories.py          3 passed
tests/security/test_auth_audit_and_backup.py    7 passed
tests/unit/test_config_and_logging.py          10 passed
tests/unit/test_job_providers.py                4 passed
tests/unit/test_scaffold.py                     2 passed
tests/unit/test_skill_extractor.py              4 passed
tests/unit/test_upload_and_resume_parser.py     4 passed

TOTAL coverage: 90% (2,557 statements, 247 missed)
  - providers/base.py: 97% (93 stmts, 3 miss)
  - providers/adzuna.py: 95% (92 stmts, 5 miss)
  - providers/manager.py: 91% (227 stmts, 20 miss)
  - providers/jooble.py: 85% (66 stmts, 10 miss)
  - providers/remotive.py: 82% (74 stmts, 13 miss)

======================== 48 passed in 62.36s (0:01:02) ========================
```

---

## 6. Recommended Next Step (Pending User Approval)

**Phase 5 — Task 1:** Streamlit theme, shared UI styling/components, programmatic `st.navigation` router, Auth screens (Login / Register), and User Dashboard backed by verified SQLite repositories and ESCO data.
