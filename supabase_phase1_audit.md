# CareerLens AI — Supabase Migration Phase 1: Read-Only Architecture & Database Audit

**Repository:** `C:\Users\muaaz\Career Lens\CareerLens-GitHub`  
**Branch:** `muaaz-careerlens-update` | **Base Commit:** `dbbc759`  
**Audit Method:** Strictly read-only code and schema inspection (zero project code modified, zero external connections made, zero production secrets or user PII accessed).

---

## Executive Summary

- **Verified State:** CareerLens AI persists all runtime application state in a single local SQLite 3 database (`data/careerlens.db`, `33` tables, `22` named indexes) and stores uploaded `.pdf`/`.txt` resumes as local files under `data/uploads/`. Because `.gitignore` excludes `*.db` and `data/uploads/*`, Streamlit Community Cloud deployments run on ephemeral container storage where user accounts, chats, resumes, and progress reset on redeploys or container restarts.
- **Architectural Readiness (Verified):** The UI layer (`views/*.py`) does **not** issue raw `sqlite3` queries directly; all persistence goes through [`src/careerlens/db/connection.py`](src/careerlens/db/connection.py), [`src/careerlens/db/repositories.py`](src/careerlens/db/repositories.py), [`src/careerlens/db/admin_ops.py`](src/careerlens/db/admin_ops.py), security modules (`src/careerlens/security/`), NLP/data loaders (`src/careerlens/nlp/`, `src/careerlens/data_pipeline/`), job provider managers (`src/careerlens/providers/`), and runtime helpers (`src/careerlens/ui/runtime.py`).
- **Exception Observed (Verified):** [`src/careerlens/nlp/coding_practice.py`](src/careerlens/nlp/coding_practice.py) intentionally uses an isolated `:memory:` SQLite instance with a read-only `set_authorizer` for SQL coding exercises; this sandbox does **not** hold persistent state and should remain on in-memory SQLite.
- **Scope:** Every section below separates **Verified Facts** (directly observed in repository source) from **Proposed Recommendations** for Supabase PostgreSQL + Supabase Storage.

---

## 1. Existing SQLite Configuration, Initialization & Backup Mechanisms

### Verified Facts
- **Configuration ([`src/careerlens/config.py`](src/careerlens/config.py), [`.env.example`](.env.example), [`.streamlit/secrets.toml.example`](.streamlit/secrets.toml.example)):**
  - `db_path` defaults to `data/careerlens.db`, overridable via `CAREERLENS_DB_PATH` (env/`.env`/Secrets) or `[storage].db_path` in Streamlit secrets.
  - `uploads_dir` defaults to `data/uploads` (override: `CAREERLENS_UPLOADS_DIR`).
  - `backups_dir` defaults to `backups` (override: `CAREERLENS_BACKUPS_DIR`).
  - `raw_data_dir` (`data/raw`) and `processed_data_dir` (`data/processed`) contain git-tracked taxonomy JSONs (`esco_v1_2_1_ict_raw.json`, `onet_31_0_it_snapshot.json`, `india_it_taxonomy_v1.json`, `india_it_taxonomy_v2.json`).
  - `CAREERLENS_GITHUB/data/` currently contains **zero** `.db` files; [`.gitignore`](.gitignore) excludes `*.db`, `*.db-shm`, `*.db-wal`, `data/uploads/*`, `backups/*`, `logs/*`, `.env`, and `.streamlit/secrets.toml`.
- **Connection & Transactions ([`src/careerlens/db/connection.py`](src/careerlens/db/connection.py)):**
  - `get_connection(db_path, read_only=...)` and `transaction(db_path, read_only=...)` configure `sqlite3.Row`, `PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout = 5000`, and for read-write connections `PRAGMA journal_mode = WAL` and `PRAGMA synchronous = NORMAL`.
- **Initialization & Dataset Bootstrap ([`src/careerlens/ui/runtime.py`](src/careerlens/ui/runtime.py), [`src/careerlens/db/schema.py`](src/careerlens/db/schema.py)):**
  - `_init_runtime_for_target()` (decorated with `@st.cache_resource`) runs `init_database(settings.db_path)` idempotently on cold start (`CREATE TABLE IF NOT EXISTS ...`, `_upgrade_additive_columns`, `_upgrade_provider_check_constraints`, `seed_it_categories` with `18` IT categories, `_seed_default_system_settings`, `_seed_default_learning_resources`).
  - Outside `env == "testing"`, if no active taxonomy exists, `ensure_active_dataset_loaded()` or `_bootstrap_public_dataset_if_empty()` loads checked-in taxonomy bundles.
- **Backup & Restore ([`src/careerlens/security/backup.py`](src/careerlens/security/backup.py), [`scripts/backup_db.py`](scripts/backup_db.py), [`views/admin_view.py`](views/admin_view.py)):**
  - `create_verified_backup` uses SQLite's online backup API (`src_conn.backup(dst_conn)`), records SHA-256 checksums in `backup_history`, and validates `PRAGMA integrity_check`, `PRAGMA foreign_key_check`, and `EXPECTED_TABLES`.
  - `restore_database_from_backup` copies a verified `.db` backup back into the target SQLite file.
- **Dependencies ([`requirements.txt`](requirements.txt), [`pyproject.toml`](pyproject.toml)):**
  - Python `>=3.12,<3.13`; `streamlit>=1.50.0,<2.0.0`, `httpx>=0.27.0,<1.0.0`, `argon2-cffi`, `pydantic`, `email-validator`, `pypdf`, `pdfplumber`, `scikit-learn`, `plotly`, `pandas`, `numpy`, `google-genai`. No PostgreSQL driver (`psycopg`) or Supabase SDK is currently declared.

---

## 2. Verified SQLite Schema Inventory (`33` Tables, `22` Indexes)

Verified directly against [`src/careerlens/db/schema.py`](src/careerlens/db/schema.py) (`EXPECTED_TABLES`, `_SCHEMA_STATEMENTS`, `_upgrade_additive_columns`, `_upgrade_provider_check_constraints`). Note that several tables receive additional columns in `_upgrade_additive_columns`: `users` (+6), `user_privacy_preferences` (+1), `ai_coach_messages` (+4), `occupations` (+3), `user_career_profiles` (+2), and `job_vacancies` (+31).

### Domain 1 — Identity, Auth, Consent & Governance (`8` Tables)

| Table | Cols | Primary Key | Unique Constraints | Foreign Keys (`ON DELETE`) |
|---|---|---|---|---|
| `users` | 18 | `id` (`INTEGER`) | `username`, `email` | `approved_by_user_id -> users(id)` (`SET NULL`) |
| `user_privacy_preferences` | 6 | `user_id` (`INTEGER`) | PK | `user_id -> users(id)` (`CASCADE`) |
| `user_approval_history` | 8 | `id` (`INTEGER`) | — | `target_user_id -> users(id)` (`CASCADE`), `actor_user_id -> users(id)` (`SET NULL`) |
| `auth_events` | 8 | `id` (`INTEGER`) | — | `user_id -> users(id)` (`SET NULL`) |
| `password_reset_tokens` | 7 | `id` (`INTEGER`) | `token_hash` | `user_id -> users(id)` (`CASCADE`), `issued_by_user_id -> users(id)` (`SET NULL`) |
| `audit_logs` | 9 | `id` (`INTEGER`) | — | `user_id -> users(id)` (`SET NULL`) |
| `system_settings` | 4 | `setting_key` (`TEXT`) | PK | `updated_by_user_id -> users(id)` (`SET NULL`) |
| `admin_notifications` | 8 | `id` (`INTEGER`) | `notif_key` | `target_user_id -> users(id)` (`CASCADE`) |

### Domain 2 — Profiles, Resumes & Skill Intelligence (`6` Tables)

| Table | Cols | Primary Key | Unique Constraints | Foreign Keys (`ON DELETE`) |
|---|---|---|---|---|
| `user_career_profiles` | 11 | `user_id` (`INTEGER`) | PK | `user_id -> users(id)` (`CASCADE`) |
| `resumes` | 13 | `id` (`INTEGER`) | `stored_filename` | `user_id -> users(id)` (`CASCADE`) |
| `resume_extractions` | 11 | `id` (`INTEGER`) | — | `resume_id -> resumes(id)` (`CASCADE`), `user_id -> users(id)` (`CASCADE`) |
| `career_recommendations` | 14 | `id` (`INTEGER`) | — | `resume_id -> resumes(id)` (`CASCADE`), `user_id -> users(id)` (`CASCADE`), `occupation_id -> occupations(id)` (`CASCADE`) |
| `skill_assessments` | 10 | `id` (`INTEGER`) | — | `user_id -> users(id)` (`CASCADE`) |
| `readiness_history` | 12 | `id` (`INTEGER`) | — | `user_id -> users(id)` (`CASCADE`), `resume_id -> resumes(id)` (`SET NULL`), `occupation_id -> occupations(id)` (`SET NULL`) |

### Domain 3 — Roadmaps, AI Career Coach & Notifications (`3` Tables)

| Table | Cols | Primary Key | Unique Constraints | Foreign Keys (`ON DELETE`) |
|---|---|---|---|---|
| `learning_roadmap_items` | 15 | `id` (`INTEGER`) | `(user_id, occupation_id, skill_name)` | `user_id -> users(id)` (`CASCADE`), `occupation_id -> occupations(id)` (`CASCADE`), `resume_id -> resumes(id)` (`SET NULL`) |
| `ai_coach_messages` | 11 | `id` (`INTEGER`) | — | `user_id -> users(id)` (`CASCADE`) |
| `user_notifications` | 9 | `id` (`INTEGER`) | `(user_id, notif_key)` | `user_id -> users(id)` (`CASCADE`) |

### Domain 4 — Interview Studio & Coding Practice (`4` Tables)

| Table | Cols | Primary Key | Unique Constraints | Foreign Keys (`ON DELETE`) |
|---|---|---|---|---|
| `interview_practice_logs` | 10 | `id` (`INTEGER`) | — | `user_id -> users(id)` (`CASCADE`), `occupation_id -> occupations(id)` (`SET NULL`) |
| `interview_sessions` | 16 | `id` (`INTEGER`) | — | `user_id -> users(id)` (`CASCADE`), `occupation_id -> occupations(id)` (`SET NULL`) |
| `interview_turns` | 23 | `id` (`INTEGER`) | — | `session_id -> interview_sessions(id)` (`CASCADE`), `user_id -> users(id)` (`CASCADE`) |
| `coding_submissions` | 14 | `id` (`INTEGER`) | — | `user_id -> users(id)` (`CASCADE`) |

### Domain 5 — Job Search Cache, Saved Jobs & Applications (`4` Tables)

| Table | Cols | Primary Key | Unique Constraints | Foreign Keys (`ON DELETE`) |
|---|---|---|---|---|
| `job_vacancies` | 57 | `id` (`INTEGER`) | `(provider_name, external_job_id)` | — |
| `job_search_cache` | 8 | `id` (`INTEGER`) | `(provider_name, query_hash)` | — |
| `saved_jobs` | 14 | `id` (`INTEGER`) | `(user_id, dedup_hash)` | `user_id -> users(id)` (`CASCADE`) |
| `job_applications` | 12 | `id` (`INTEGER`) | — | `user_id -> users(id)` (`CASCADE`), `saved_job_id -> saved_jobs(id)` (`SET NULL`) |

### Domain 6 — Reference Taxonomy, Resources & Operations (`8` Tables)

| Table | Cols | Primary Key | Unique Constraints | Foreign Keys (`ON DELETE`) |
|---|---|---|---|---|
| `dataset_versions` | 14 | `id` (`INTEGER`) | `(dataset_name, version_tag, checksum_sha256)` | `ingested_by_user_id -> users(id)` (`SET NULL`) |
| `it_categories` | 5 | `id` (`INTEGER`) | `slug`, `name`, `display_order` | — |
| `occupations` | 14 | `id` (`INTEGER`) | `(dataset_version_id, occupation_code)` | `dataset_version_id -> dataset_versions(id)` (`CASCADE`), `category_id -> it_categories(id)` (`NO ACTION`) |
| `skills` | 9 | `id` (`INTEGER`) | `(dataset_version_id, skill_code)` | `dataset_version_id -> dataset_versions(id)` (`CASCADE`) |
| `occupation_skill_map` | 6 | `id` (`INTEGER`) | `(occupation_id, skill_id)` | `dataset_version_id -> dataset_versions(id)` (`CASCADE`), `occupation_id -> occupations(id)` (`CASCADE`), `skill_id -> skills(id)` (`CASCADE`) |
| `learning_resources` | 7 | `id` (`INTEGER`) | `skill_keyword` | `updated_by_user_id -> users(id)` (`SET NULL`) |
| `api_usage_log` | 8 | `id` (`INTEGER`) | — | — |
| `backup_history` | 8 | `id` (`INTEGER`) | `backup_filename` | `created_by_user_id -> users(id)` (`SET NULL`) |

**Verified Indexes (`22`):**
`idx_resumes_user_uploaded`, `idx_extractions_resume`, `idx_occupations_category_active`, `idx_occ_skill_lookup`, `idx_rec_resume_score`, `idx_vacancies_dedup`, `idx_vacancies_city`, `idx_api_usage_provider_time`, `idx_audit_created`, `idx_roadmap_user_occ`, `idx_assessments_user_created`, `idx_readiness_user_time`, `idx_apps_user_updated`, `idx_interview_user_time`, `idx_interview_sessions_user_time`, `idx_interview_turns_session`, `idx_interview_turns_user`, `idx_coding_subs_user_time`, `idx_coach_user_time`, `idx_coach_user_conv`, `idx_approval_hist_user`, `idx_auth_events_time`.

---

## 3. Foreign Keys & Relationship Diagram

```mermaid
erDiagram
    users ||--o| user_privacy_preferences : "privacy consent"
    users ||--o| user_career_profiles : "onboarding & goals"
    users ||--o{ resumes : "uploads"
    users ||--o{ skill_assessments : "completes"
    users ||--o{ readiness_history : "scores"
    users ||--o{ learning_roadmap_items : "tracks"
    users ||--o{ ai_coach_messages : "conversations"
    users ||--o{ interview_sessions : "sessions"
    users ||--o{ interview_practice_logs : "practice logs"
    users ||--o{ coding_submissions : "code runs"
    users ||--o{ saved_jobs : "bookmarks"
    users ||--o{ job_applications : "applications"
    users ||--o{ user_notifications : "alerts"
    users ||--o{ user_approval_history : "reviews"
    users ||--o{ auth_events : "login audit"
    users ||--o{ audit_logs : "security audit"
    users ||--o{ password_reset_tokens : "recovery"
    users ||--o{ admin_notifications : "targets"
    users ||--o{ backup_history : "creates"
    users ||--o{ system_settings : "updates"
    users ||--o{ learning_resources : "curates"
    users ||--o{ dataset_versions : "ingests"

    resumes ||--o{ resume_extractions : "parsed into"
    resumes ||--o{ career_recommendations : "generates"
    resumes ||--o{ readiness_history : "referenced by"
    resumes ||--o{ learning_roadmap_items : "referenced by"

    dataset_versions ||--o{ occupations : "versions"
    dataset_versions ||--o{ skills : "versions"
    dataset_versions ||--o{ occupation_skill_map : "versions"
    it_categories ||--o{ occupations : "categorizes"
    occupations ||--o{ occupation_skill_map : "maps"
    skills ||--o{ occupation_skill_map : "mapped to"
    occupations ||--o{ career_recommendations : "matched role"
    occupations ||--o{ learning_roadmap_items : "target role"
    occupations ||--o{ interview_sessions : "target role"
    occupations ||--o{ interview_practice_logs : "target role"
    occupations ||--o{ readiness_history : "target role"

    interview_sessions ||--o{ interview_turns : "contains"
    saved_jobs ||--o{ job_applications : "linked to"
```

---

## 4. Verified Authentication, User Identity & Isolation Model

From [`src/careerlens/security/auth.py`](src/careerlens/security/auth.py), [`src/careerlens/ui/runtime.py`](src/careerlens/ui/runtime.py), [`views/auth_view.py`](views/auth_view.py), and [`app.py`](app.py):

- **Password Hashing & Lockout:** Passwords are hashed with **Argon2id** (`_PASSWORD_HASHER`: `time_cost=2`, `memory_cost=65536`, `parallelism=2`, `hash_len=32`, `salt_len=16`), with automatic rehash on login if parameters change. Plaintext passwords are never stored. Accounts lock for `15` minutes (`ACCOUNT_LOCKOUT_MINUTES`) after `5` failed login attempts (`MAX_FAILED_LOGIN_ATTEMPTS`).
- **Identifiers & Normalization:** `register_user` normalizes usernames (`^[a-z0-9_.-]{3,32}$`) and emails (`validate_email(..., check_deliverability=False).normalized.lower()`). `authenticate_user` and `redeem_password_reset_token` use `_normalize_login_identifier()` (supporting whitespace, `@username`, and email normalization) with `LOWER(username) = ? OR LOWER(email) = ?`.
- **Roles, Approval & MFA:** Roles are `'user'` and `'admin'`; public registration hard-blocks `role='admin'` unless `allow_admin_creation=True` (`scripts/create_admin.py` / `scripts/manage_local_accounts.py`). Approval states are `'pending'`, `'approved'`, `'rejected'`, and `'suspended'`. Administrators support RFC 6238 TOTP MFA (`mfa_secret`, `mfa_enabled`) and portal isolation (`PortalMismatchError`).
- **Consent & Data Isolation:** Every user gets a `user_privacy_preferences` row (`consent_resume_storage`, `consent_analytics_aggregation`, `consent_external_ai`, `retention_days`). All repository/UI queries call `require_owner_or_admin(...)` or `require_admin(...)` (`user_id` scoping), and `AuthenticatedUser` omits `password_hash`. Streamlit `st.session_state` stores only `careerlens_user_id` (int), `careerlens_session_portal`, and activity timeout timestamp (`DEFAULT_SESSION_TIMEOUT_MINUTES = 60`).

---

## 5. Existing File Upload & Disk Storage Implementation

From [`src/careerlens/security/upload_guard.py`](src/careerlens/security/upload_guard.py), [`src/careerlens/nlp/pipeline.py`](src/careerlens/nlp/pipeline.py), [`src/careerlens/db/repositories.py`](src/careerlens/db/repositories.py), and `views/`:

- **Validation ([`upload_guard.py`](src/careerlens/security/upload_guard.py)):**
  - Enforces `.pdf` / `.txt` only, `<= 5 MB` (`MAX_RESUME_SIZE_BYTES`), `PDF_MAGIC_BYTES` (`%PDF-`) for PDFs, and UTF-8 / cp1252 printable ratio (`>= 0.85`) without null bytes for TXT.
  - Computes `sha256_hash` and generates traversal-safe UUID filenames: `u{user_id}_{uuid4.hex}{ext}`.
- **Storage & Deletion:**
  - [`process_and_store_resume`](src/careerlens/nlp/pipeline.py) calls `save_validated_upload(validated, uploads_dir)` (writing bytes locally to `settings.uploads_dir`) and inserts metadata + `extracted_text` into `resumes`, extractions into `resume_extractions`, and matches into `career_recommendations`.
  - [`delete_user_resume`](src/careerlens/db/repositories.py) and account deletion (`delete_user_account` / `admin_delete_user_account`) remove the DB record and call `_safe_unlink_upload(uploads_dir, stored_filename)` cleanly.
  - Direct callers passing `settings.uploads_dir`: `views/resume_view.py`, `views/coach_view.py`, `views/privacy_view.py`, `views/admin_users_view.py`, `src/careerlens/db/admin_ops.py` (`_dir_size_bytes(settings.uploads_dir)`).

---

## 6. Database Access Audit & Affected Python Files

Verified scan across all non-test `.py` files for `sqlite3`, `get_connection`, `transaction`, `uploads_dir`, `backups_dir`, and SQLite-only syntax idioms (`?` placeholders, `.lastrowid`, `INSERT OR IGNORE`, `INSERT OR REPLACE`, `PRAGMA`, `sqlite_master`, `date(...)`):

### Affected Files (`25` non-test Python files + config/requirements)

| Category | Exact Verified Files | Verified SQLite / Storage Dependencies |
|---|---|---|
| Config & Runtime | `src/careerlens/config.py`, `src/careerlens/ui/runtime.py`, `.streamlit/secrets.toml.example`, `.env.example`, `requirements.txt` | Relative SQLite/upload paths, `st.secrets`, `sqlite3` imports at `runtime.py` (`L7`, `L182`, `L392`, `L458`), missing Postgres/Storage drivers |
| Core DB Layer | `src/careerlens/db/connection.py`, `src/careerlens/db/schema.py` | `sqlite3.connect`, WAL/FK `PRAGMA`s (`4` + `7` PRAGMAs), `sqlite_master` (`3`), `INSERT OR IGNORE` (`2`), `AUTOINCREMENT` |
| Repositories & Admin | `src/careerlens/db/repositories.py`, `src/careerlens/db/admin_ops.py` | `263` + `93` `?` params, `6` + `2` `.lastrowid`, `3` + `4` `PRAGMA`s, `_safe_unlink_upload`, `_dir_size_bytes` |
| Security & Backup | `src/careerlens/security/auth.py`, `src/careerlens/security/audit.py`, `src/careerlens/security/upload_guard.py`, `src/careerlens/security/backup.py` | `66` + `10` + `8` `?` params, `.lastrowid` (`1` + `1`), `INSERT OR REPLACE` (`1`), `sqlite3` error classes, `PRAGMA` + `.backup()` + local upload write |
| NLP & Data Pipeline | `src/careerlens/data_pipeline/ingestor.py`, `src/careerlens/nlp/pipeline.py`, `src/careerlens/nlp/ai_coach.py`, `src/careerlens/nlp/matcher.py`, `src/careerlens/nlp/intelligence.py`, `src/careerlens/nlp/roadmap.py`, `src/careerlens/nlp/skill_extractor.py` | `?` params (`51` + `49` + `10` + `15`), `.lastrowid` (`1` + `1`), `PRAGMA table_info(occupations)` (`matcher.py:96`), `save_validated_upload`, `create_verified_backup` |
| Job Providers & Analytics | `src/careerlens/providers/manager.py`, `src/careerlens/providers/companies.py`, `src/careerlens/providers/internship_intelligence.py`, `src/careerlens/analytics/charts.py` | `98` + `12` `?` params, `sqlite3.OperationalError` (`companies.py:1315`), `sqlite3.Row` checks, `date(...)` helpers |
| Views & Scripts | `views/resume_view.py`, `views/coach_view.py`, `views/privacy_view.py`, `views/admin_users_view.py`, `views/admin_view.py`, `scripts/manage_local_accounts.py`, `scripts/backup_db.py` | Pass `settings.db_path`, `settings.uploads_dir`, `settings.backups_dir`; `views/*.py` have **zero** direct `sqlite3` imports (1 `date(...)` check noted in `admin_view.py` is Python/regex) |
| **Excluded (Keep SQLite)** | `src/careerlens/nlp/coding_practice.py` | Intentionally uses ephemeral `sqlite3.connect(":memory:")` with `set_authorizer` for student SQL sandbox queries |

---

## 7. Proposed PostgreSQL Migration Mapping (`33` Tables)

### Cross-Cutting Type Rules (Recommendation)
- `INTEGER PRIMARY KEY AUTOINCREMENT` → `BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY` (allows importing existing IDs during backfill, followed by `setval(pg_get_serial_sequence(...), MAX(id))`).
- `INTEGER ... CHECK (col IN (0, 1))` → `BOOLEAN NOT NULL DEFAULT FALSE/TRUE` (requires updating SQL comparisons `= 1` / `= 0` or keeping a dialect helper).
- `*_json TEXT` columns (e.g., `details_json`, `extracted_skills_json`, `visual_payload_json`, `required_skills_json`) → `JSONB` (or `TEXT` initially if maximizing SQL query drop-in compatibility, with `JSONB` preferred for structured indexing).
- Timestamp `TEXT` columns (`created_at`, `updated_at`, `expires_at`, etc.) → `TIMESTAMPTZ` (accepting ISO-8601 strings natively in Postgres).
- `REAL` (`tfidf_similarity`, `score`, `stipend_monthly_inr`, `weight`) → `DOUBLE PRECISION`.
- `resumes`: **Add nullable columns** `storage_bucket TEXT`, `storage_object_key TEXT UNIQUE` in PostgreSQL to map uploaded files in Supabase Storage cleanly while keeping `stored_filename` for backward compatibility.
- SQLite `INSERT OR IGNORE` / `INSERT OR REPLACE` → `ON CONFLICT (...) DO NOTHING` / `ON CONFLICT (...) DO UPDATE SET ...`.
- `cursor.lastrowid` → `INSERT ... RETURNING id` via a thin DB adapter helper (`execute_returning_id`).

### Per-Table Mapping Summary (`33 -> 33`, 1:1 Structural Parity)

1. **`users`** → `public.users` (`id BIGINT IDENTITY`, `is_active BOOLEAN`, `mfa_enabled BOOLEAN`, `approved_at`/`locked_until`/`created_at`/`updated_at`/`last_login_at TIMESTAMPTZ`, preserve `CHECK` constraints + `UNIQUE(username)`, `UNIQUE(email)`).
2. **`user_privacy_preferences`** → `public.user_privacy_preferences` (`user_id BIGINT PK`, `consent_* BOOLEAN`, `retention_days INTEGER`, `updated_at TIMESTAMPTZ`).
3. **`user_approval_history`** → `public.user_approval_history` (`id BIGINT IDENTITY`, `created_at TIMESTAMPTZ`, index preserved).
4. **`auth_events`** → `public.auth_events` (`id BIGINT IDENTITY`, `created_at TIMESTAMPTZ`, index preserved).
5. **`password_reset_tokens`** → `public.password_reset_tokens` (`id BIGINT IDENTITY`, `expires_at`/`used_at`/`created_at TIMESTAMPTZ`).
6. **`audit_logs`** → `public.audit_logs` (`id BIGINT IDENTITY`, `details_json JSONB`, `created_at TIMESTAMPTZ`).
7. **`system_settings`** → `public.system_settings` (`setting_key TEXT PK`, `updated_at TIMESTAMPTZ`).
8. **`admin_notifications`** → `public.admin_notifications` (`id BIGINT IDENTITY`, `is_read BOOLEAN`, `created_at TIMESTAMPTZ`).
9. **`user_career_profiles`** → `public.user_career_profiles` (`user_id BIGINT PK`, `onboarding_completed BOOLEAN`, `self_assessed_skills_json JSONB`, `updated_at TIMESTAMPTZ`).
10. **`resumes`** → `public.resumes` (`id BIGINT IDENTITY`, `extraction_warnings_json JSONB`, `uploaded_at TIMESTAMPTZ`, **recommended new cols:** `storage_bucket TEXT`, `storage_object_key TEXT UNIQUE`).
11. **`resume_extractions`** → `public.resume_extractions` (`id BIGINT IDENTITY`, `*_json JSONB`, `experience_years_* DOUBLE PRECISION`, `created_at TIMESTAMPTZ`).
12. **`career_recommendations`** → `public.career_recommendations` (`id BIGINT IDENTITY`, `tfidf_similarity`..`overall_match_score DOUBLE PRECISION`, `*_json JSONB`, `created_at TIMESTAMPTZ`).
13. **`skill_assessments`** → `public.skill_assessments` (`id BIGINT IDENTITY`, `average_score DOUBLE PRECISION`, `*_json JSONB`, `created_at TIMESTAMPTZ`).
14. **`readiness_history`** → `public.readiness_history` (`id BIGINT IDENTITY`, score components `DOUBLE PRECISION`, `explanation_json JSONB`, `computed_at TIMESTAMPTZ`).
15. **`learning_roadmap_items`** → `public.learning_roadmap_items` (`id BIGINT IDENTITY`, `UNIQUE(user_id, occupation_id, skill_name)`, `created_at`/`updated_at TIMESTAMPTZ`).
16. **`ai_coach_messages`** → `public.ai_coach_messages` (`id BIGINT IDENTITY`, `used_context_json JSONB`, `visual_payload_json JSONB`, `created_at`/`updated_at TIMESTAMPTZ`).
17. **`user_notifications`** → `public.user_notifications` (`id BIGINT IDENTITY`, `is_read BOOLEAN`, `UNIQUE(user_id, notif_key)`, `created_at TIMESTAMPTZ`).
18. **`interview_practice_logs`** → `public.interview_practice_logs` (`id BIGINT IDENTITY`, `completed BOOLEAN`, `practiced_at TIMESTAMPTZ`).
19. **`interview_sessions`** → `public.interview_sessions` (`id BIGINT IDENTITY`, `avg_score DOUBLE PRECISION`, `final_report_json JSONB`, `started_at`/`updated_at`/`completed_at TIMESTAMPTZ`).
20. **`interview_turns`** → `public.interview_turns` (`id BIGINT IDENTITY`, `timed_out BOOLEAN`, score metrics `DOUBLE PRECISION`, `*_json JSONB`, `created_at TIMESTAMPTZ`).
21. **`coding_submissions`** → `public.coding_submissions` (`id BIGINT IDENTITY`, `results_json JSONB`, `created_at TIMESTAMPTZ`).
22. **`job_vacancies`** → `public.job_vacancies` (`id BIGINT IDENTITY`, all `57` cols mapped 1:1, booleans `is_remote`/`salary_is_predicted`/`salary_verified`/`is_active`/`university_nomination_required` mapped to `BOOLEAN`, arrays to `JSONB`, timestamps to `TIMESTAMPTZ`, `UNIQUE(provider_name, external_job_id)`).
23. **`job_search_cache`** → `public.job_search_cache` (`id BIGINT IDENTITY`, `query_params_json`/`vacancy_ids_json JSONB`, `fetched_at`/`expires_at TIMESTAMPTZ`).
24. **`saved_jobs`** → `public.saved_jobs` (`id BIGINT IDENTITY`, `is_remote BOOLEAN`, `skill_match_pct DOUBLE PRECISION`, `UNIQUE(user_id, dedup_hash)`, `created_at TIMESTAMPTZ`).
25. **`job_applications`** → `public.job_applications` (`id BIGINT IDENTITY`, `applied_at`/`updated_at TIMESTAMPTZ`).
26. **`dataset_versions`** → `public.dataset_versions` (`id BIGINT IDENTITY`, `validation_summary_json JSONB`, `ingested_at`/`activated_at TIMESTAMPTZ`).
27. **`it_categories`** → `public.it_categories` (`id BIGINT IDENTITY`, `slug`/`name`/`display_order UNIQUE`).
28. **`occupations`** → `public.occupations` (`id BIGINT IDENTITY`, `alt_labels_json`/`profile_metadata_json JSONB`, `is_active BOOLEAN`).
29. **`skills`** → `public.skills` (`id BIGINT IDENTITY`, `alt_labels_json JSONB`).
30. **`occupation_skill_map`** → `public.occupation_skill_map` (`id BIGINT IDENTITY`, `weight DOUBLE PRECISION`, `UNIQUE(occupation_id, skill_id)`).
31. **`learning_resources`** → `public.learning_resources` (`id BIGINT IDENTITY`, `skill_keyword UNIQUE`, `updated_at TIMESTAMPTZ`).
32. **`api_usage_log`** → `public.api_usage_log` (`id BIGINT IDENTITY`, `success BOOLEAN`, `requested_at TIMESTAMPTZ`).
33. **`backup_history`** → `public.backup_history` (`id BIGINT IDENTITY`, `verified_restore BOOLEAN`, `created_at TIMESTAMPTZ`).

---

## 8. Proposed Supabase Storage Bucket Design (Recommendation)

1. **`careerlens-resumes` (Private Bucket — `public = false`):**
   - **Object Key Pattern:** `users/{user_id}/{uuid4_hex}{ext}` (preserves user-prefixed non-guessable names from `upload_guard.py`).
   - **Constraints:** `file_size_limit = 5242880` (`5 MB`), `allowed_mime_types = ['application/pdf', 'text/plain']`.
   - **Access Pattern:** Backend uploads/downloads/deletes exclusively via authenticated Python service after passing `require_owner_or_admin(...)` and `user_privacy_preferences.consent_resume_storage` verification. Never expose public URLs; use short-lived signed URLs (`<= 60s`) or server bytes only when authorized.
   - **Deletion Parity:** Update `delete_user_resume`, `delete_user_account`, and `admin_delete_user_account` to remove both the Postgres row and Storage object via a storage abstraction (`LocalResumeStorage` vs `SupabaseResumeStorage`).
2. **`careerlens-backups` (Optional Admin Private Bucket — `public = false`):**
   - Stores logical JSON/archive exports created by admins (supplements Supabase managed Postgres backups / Point-in-Time Recovery).

---

## 9. Proposed Row Level Security (RLS) Policies (Recommendation)

Enable `ALTER TABLE public.<table> ENABLE ROW LEVEL SECURITY;` across **all `33` tables** prior to production cutover so PostgREST (`anon` / `authenticated` JWT keys) can never bypass Streamlit RBAC:

1. **Default-Deny `anon` Access:** No `anon` policies created on any table.
2. **Per-Transaction Session GUC Context:** When Streamlit opens a backend transaction via `DATABASE_URL` / pooler, set transaction-local attributes:
   `SELECT set_config('app.current_user_id', '<id>', true);` and `SELECT set_config('app.current_user_role', '<role>', true);`
   *(Note: Also configure dedicated restricted DB role or ensure `FORCE ROW LEVEL SECURITY` / non-superuser app role if leveraging Postgres RLS strictly on backend queries, since Supabase `postgres`/`service_role` bypasses RLS by default.)*
3. **Policy Tiers:**
   - **Strict User-Owned (`16` tables):** `user_privacy_preferences`, `user_career_profiles`, `resumes`, `resume_extractions`, `career_recommendations`, `learning_roadmap_items`, `skill_assessments`, `readiness_history`, `saved_jobs`, `job_applications`, `interview_practice_logs`, `interview_sessions`, `interview_turns`, `coding_submissions`, `user_notifications`, `ai_coach_messages`:
     `USING (user_id = NULLIF(current_setting('app.current_user_id', true), '')::bigint OR current_setting('app.current_user_role', true) = 'admin')` with matching `WITH CHECK`.
   - **Reference & Public Job Feeds (`7` tables):** `dataset_versions`, `it_categories`, `occupations`, `skills`, `occupation_skill_map`, `learning_resources`, `job_vacancies`:
     `SELECT` permitted for active session roles (`current_user_id` set or taxonomy bootstrap); writes restricted to `'admin'` / migration service.
   - **Admin & Security Governance (`10` tables):** `users` (self-read/update non-privileged fields; full admin access; auth pre-check lookup scoped safely), `user_approval_history`, `auth_events`, `audit_logs`, `password_reset_tokens`, `system_settings`, `admin_notifications`, `api_usage_log`, `backup_history`, `job_search_cache`:
     Restricted to `current_setting('app.current_user_role', true) = 'admin'` and scoped server auth/cache workflows only (never readable via PostgREST `anon`/`authenticated`).
   - **Storage (`storage.objects`):** Bucket `'careerlens-resumes'` restricted to owner folder `(storage.foldername(name))[1] = 'users'` and `(storage.foldername(name))[2] = auth/app user_id`, with direct client access disabled while Streamlit proxies validated uploads/downloads.

---

## 10. Migration Dependency Order (Topological Backfill Sequence)

1. **Tier 0 (Schema & Sequences):** Apply Postgres DDL (`33` tables, `22` indexes, constraints, RLS).
2. **Tier 1 (Seed & Reference Roots):** `system_settings` (global settings without user FK or null FK), `it_categories` (`18` rows), `learning_resources`.
3. **Tier 2 (Identity Root):** `users` (self-FK `approved_by_user_id` inserted `NULL` first or topologically updated after all users exist).
4. **Tier 3 (User Profile & Taxonomy Roots):** `user_privacy_preferences`, `user_career_profiles`, `dataset_versions` -> `occupations`, `skills` -> `occupation_skill_map`.
5. **Tier 4 (User Uploads & Matching):** `resumes` + **upload resume blobs to `careerlens-resumes`** -> `resume_extractions`, `career_recommendations`, `skill_assessments`, `readiness_history`, `learning_roadmap_items`.
6. **Tier 5 (Jobs, Coach, Interviews & Coding):** `job_vacancies`, `job_search_cache`, `saved_jobs` -> `job_applications`, `interview_practice_logs`, `interview_sessions` -> `interview_turns`, `coding_submissions`, `ai_coach_messages`, `user_notifications`.
7. **Tier 6 (Governance & Logs):** `user_approval_history`, `admin_notifications`, `auth_events`, `audit_logs`, `password_reset_tokens`, `api_usage_log`, `backup_history`.
8. **Tier 7 (Sequence Sync & Verification):** Reset every `BIGINT IDENTITY` sequence (`setval(pg_get_serial_sequence(...), COALESCE(MAX(id), 1))`) and verify row-count + FK parity across all `33` tables.

---

## 11. Security Risks, Compatibility Issues & Rollback Strategy

### Key Compatibility Issues (Verified from Codebase)
1. **SQLite-Only Syntax (`?`, `.lastrowid`, `INSERT OR IGNORE/REPLACE`, `PRAGMA`):** Direct scan confirmed `590+` `?` placeholders, `12` `.lastrowid` usages, `7` `sqlite_master`/`PRAGMA table_info` schema checks, and `3` `INSERT OR IGNORE/REPLACE` statements.
2. **Boolean Integer Checks (`0/1` vs Postgres `BOOLEAN`):** Queries passing `1`/`0` parameters against `BOOLEAN` columns in `psycopg` fail type coercion unless columns/queries normalize `bool` cleanly.
3. **Date Functions (`date(...)`):** Verified in `analytics/charts.py`, `providers/internship_intelligence.py`, and `admin_ops.py` analytics windows.
4. **IPv4 vs IPv6 in Streamlit Community Cloud:** Direct Supabase DB hosts (`db.<ref>.supabase.co:5432`) can fail IPv6 resolution from Streamlit Cloud containers; **recommendation:** connect strictly through Supabase's **Supavisor Session/Transaction Pooler** hostname (`pooler.supabase.com`) with `sslmode=require`.
5. **Dual Concurrent Startup Initialization:** Multiple Streamlit user sessions opening simultaneously on cold start could race `CREATE TABLE` / taxonomy seeding; **recommendation:** use `pg_advisory_lock` inside schema bootstrap alongside `@st.cache_resource`.

### Security Risks
- **Service Key Exposure:** `SUPABASE_SERVICE_ROLE_KEY` and `DATABASE_URL` must stay server-only, never passed into custom HTML/JS iframes (`auth_component`, `coach_composer`, `coach_stage`), and added to `AppSettings.secret_values()` for automatic log redaction.
- **Unprotected PostgREST Tables:** Leaving RLS disabled exposes `users` (`password_hash`, `mfa_secret`) via Supabase's Data API even if unused; **enable RLS on all `33` tables from day one**.
- **Orphaned Storage Files / DB Rows:** On resume upload, validate & upload blob before committing Postgres row (cleaning up blob on DB rollback); on delete, remove row & unlink Storage object atomically with audit logging.

### Rollback Strategy
- **Dual-Backend Switch (`DATABASE_URL`):** Keep the SQLite backend (`data/careerlens.db`) cleanly intact behind the repository/connection interface during rollout. If PostgreSQL exhibits any issue after Cloud cutover, removing/unsetting `DATABASE_URL` in Streamlit Secrets immediately reverts runtime persistence cleanly back to SQLite without code rollback, while existing Postgres data remains untouched for inspection or re-export.
- **Dual-Write / Verification Check Before Decommissioning Local Backups:** Export a verified snapshot before any schema migration, and run idempotent `migrate_sqlite_to_supabase.py` dry-runs on a staging project first.

---

## 12. Phased Implementation Roadmap (Waiting Approval)

| Phase | Scope | Verification Gate |
|---|---|---|
| **Phase 1 (Current)** | Strictly read-only audit & design specification (`supabase_phase1_audit.md`) | User sign-off on identity & migration decisions |
| **Phase 2** | Dependency setup (`psycopg`, storage client), dual-backend `connection.py` + `schema_pg.py` with `pg_advisory_lock` | Unit & schema tests pass on both SQLite and Postgres |
| **Phase 3** | Port SQLite-specific queries (`INSERT OR IGNORE/REPLACE`, `RETURNING id`, booleans, JSONB, dates) across `auth.py`, `repositories.py`, `admin_ops.py`, `ingestor.py`, `pipeline.py`, `providers/`, `nlp/`, `runtime.py` | Full unit, integration & security suites pass on **both** SQLite and Postgres |
| **Phase 4** | Integrate private `careerlens-resumes` Supabase Storage backend + retention/delete parity (`upload_guard.py`, `pipeline.py`, `repositories.py`) | Upload, extraction, isolation & cascade-delete tests pass |
| **Phase 5** | Apply RLS policies on all `33` tables + Storage policies + transaction-scoped GUC context + update `backup.py` for Postgres logical backups | Security & cross-user IDOR isolation verification passes |
| **Phase 6** | Implement & dry-run idempotent `scripts/migrate_sqlite_to_supabase.py` + sequence validation + run full Playwright E2E suite | Row counts, FKs, Argon2id logins, Coach history, resumes & interviews pass E2E |
| **Phase 7** | Configure production Streamlit Secrets (`DATABASE_URL` pooler URI + Supabase Storage keys), deploy to `muaaz-careerlens-update`, verify persistence across Cloud reboot | Registered test user survives container reboot & redeploy |

---

### Unresolved Questions for Approval Before Phase 2
1. **Auth Identity Strategy:** Confirm keeping Argon2id `public.users` (`BIGINT` PKs) on Supabase PostgreSQL (recommended, minimal blast radius across `22` FK relationships and existing MFA/approval/lockout logic) vs. migrating identities to `auth.users` UUIDs.
2. **Existing Local Data Import:** Confirm whether Phase 6/7 should migrate the local development SQLite records (`careerlens_app/data/careerlens.db`) into Supabase or initialize a clean production database (taxonomy + fresh admin bootstrap only).
3. **Database Connectivity Mode:** Confirm using Supabase Supavisor **Session/Transaction Pooler (IPv4, `sslmode=require`)** for Streamlit Community Cloud compatibility.
