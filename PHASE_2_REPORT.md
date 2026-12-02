# CareerLens AI — Phase 2: Foundation and Database Report

**Project Name:** CareerLens AI  
**Phase:** Phase 2 — Foundation, Database, Security & Dataset Ingestion  
**Date:** 2026-11-30  
**Target Directory:** `c:\Users\muaaz\Career Lens\careerlens_app\`  
**Verification Verdict:** `VERDICT: PASS` (30/30 pytest tests passed, `ruff check .` 0 errors)  

> **Clean-Slate Compliance Note:** Built entirely from scratch inside `careerlens_app/`. No pre-existing repository source code inside `CareerLens-AI/` was inspected, imported, or reused.

---

## 1. Phase 2 Objectives & Deliverables Status

| Phase 2 Requirement | Status | Key Artifacts | Verification Evidence |
| :--- | :--- | :--- | :--- |
| Clean Project Structure | **IMPLEMENTED AND VERIFIED** | `careerlens_app/` tree, `pyproject.toml`, `.gitignore`, `.env.example`, `.streamlit/config.toml` | `tests/unit/test_scaffold.py` (`2/2` passed) |
| Virtual Environment & Dependencies | **IMPLEMENTED AND VERIFIED** | `.venv` (`Python 3.12.10`), `requirements.txt` | `pip install` exit `0`; core imports verified (`streamlit 1.67.0`, `plotly 6.9.0`, `scikit-learn 1.9.1`, `pydantic 2.14.4`) |
| Configuration & Domain Constants | **IMPLEMENTED AND VERIFIED** | `src/careerlens/constants.py`, `src/careerlens/config.py` | `tests/unit/test_config_and_logging.py` (`100%` coverage on `constants.py`, `97%` on `config.py`) |
| Redacted File & DB Audit Logging | **IMPLEMENTED AND VERIFIED** | `src/careerlens/security/logging_utils.py`, `src/careerlens/security/audit.py` | Verified query-key, auth-header, dict-key, and traceback secret scrubbing (`100%` coverage on `audit.py`) |
| SQLite 15-Table Database & WAL | **IMPLEMENTED AND VERIFIED** | `src/careerlens/db/connection.py`, `src/careerlens/db/schema.py` | `tests/integration/test_database_schema.py` (`4/4` passed, `100%` coverage) |
| Authentication, RBAC & IDOR Guards | **IMPLEMENTED AND VERIFIED** | `src/careerlens/security/auth.py`, `scripts/create_admin.py` | `tests/security/test_auth_audit_and_backup.py` (`7/7` passed, Argon2id, 5-attempt lockout, RBAC/IDOR audit) |
| Atomic SQLite Backup & Restore | **IMPLEMENTED AND VERIFIED** | `src/careerlens/security/backup.py`, `scripts/backup_db.py` | Verified `Connection.backup()`, SHA-256 check, tamper rejection, and full data restore |
| Schema Validation & India IT Dataset Ingestion | **IMPLEMENTED AND VERIFIED** | `src/careerlens/data_pipeline/validators.py`, `esco_loader.py`, `ingestor.py`, `scripts/ingest_datasets.py` | Live ESCO `v1.2.1` fetch into immutable `data/raw/esco_v1_2_1_ict_raw.json`; `88` IT occupations, `979` skills, `5,365` relations ingested across all `18` IT categories |
| Parameterized User-Scoped & Admin Repositories | **IMPLEMENTED AND VERIFIED** | `src/careerlens/db/repositories.py` | `tests/integration/test_repositories.py` (`3/3` passed, `96%` coverage) |
| Core AI Modules (Resume/NLP/Matching) | **NOT IMPLEMENTED** | Deferred to Phase 3 per workflow | Starts after user approval |
| Job Provider APIs & Streamlit UI Pages | **NOT IMPLEMENTED** | Deferred to Phases 4 & 5 per workflow | Starts after Phases 3 & 4 |

---

## 2. Architecture & Security Controls Implemented

### 2.1 Database & Data Separation (`src/careerlens/db/`)
- **WAL & Integrity Enforcement (`connection.py`):** Every connection sets `PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout = 5000`, `PRAGMA journal_mode = WAL`, and `PRAGMA synchronous = NORMAL` (plus URI `?mode=ro` read-only support).
- **15 Normalized Tables (`schema.py`):**
  1. `users`
  2. `user_privacy_preferences`
  3. `resumes`
  4. `resume_extractions`
  5. `dataset_versions`
  6. `it_categories` (idempotently seeded with the exact 18 India IT categories)
  7. `occupations` *(Reference taxonomy only)*
  8. `skills` *(Reference taxonomy only)*
  9. `occupation_skill_map` (`essential` vs. `optional` relations)
  10. `career_recommendations`
  11. `job_vacancies` *(Strictly isolated live external vacancies)*
  12. `job_search_cache`
  13. `api_usage_log`
  14. `audit_logs`
  15. `backup_history`
- **User-Scoped & Admin Repositories (`repositories.py`):** Every query uses parameterized `?` SQL bindings, enforces `require_owner_or_admin()` on user resources (privacy preferences, resume listing/deletion, data export, account deletion), validates safe upload unlinking inside `uploads_dir`, and enforces `require_admin()` on system telemetry and user status toggling.

### 2.2 Security & Backup Verification (`src/careerlens/security/`)
- **Argon2id Authentication (`auth.py`):** Uses `argon2.PasswordHasher(type=Type.ID)` with strength checks (`>= 8` chars, upper, lower, digit), generic `"Invalid credentials."` anti-enumeration errors, `5`-attempt / `15`-minute lockout persisted outside failed transaction rollbacks, and blocked self-assignment of `admin` during public signup.
- **Secret-Redacted Logging (`logging_utils.py`, `audit.py`):** Rotating UTF-8 file logs scrub secrets in both log messages and exception tracebacks; `audit_logs` sanitizes dictionary keys and string values before `json.dumps()` and guards against stale `user_id` foreign-key references after account deletion.
- **Verified Backups (`backup.py`):** Creates online snapshots via `sqlite3.Connection.backup()`, validates SHA-256 checksums, runs `PRAGMA integrity_check` + `PRAGMA foreign_key_check` + 15-table checks on an isolated temporary copy, and verifies live database restoration.

### 2.3 Verified India IT Taxonomy Ingestion (`src/careerlens/data_pipeline/`)
- **Immutable Source Attribution:** Fetched real **ESCO `v1.2.1`** (`CC BY 4.0`) ICT occupation and skill concepts directly from `https://ec.europa.eu/esco/api` and persisted the untouched snapshot at `data/raw/esco_v1_2_1_ict_raw.json`.
- **Strict India IT Filtering & Validation (`validators.py`, `esco_loader.py`):**
  - Enforces ICT ISCO-08 codes (`133x`, `25xx`, `35xx`, plus digital UI/UX roles in `2166`), explicitly excluding non-IT occupations (e.g., animators, broadcast/aviation technicians, healthcare/retail).
  - Maps NCO-2015 4-digit codes and aligns all **18 India IT categories** (83 ESCO ICT occupations + 5 India IT specialization tracks using verified ESCO skill URIs), producing `data/processed/india_it_taxonomy_v1.json`.
- **Live SQLite Active Taxonomy (`data/careerlens.db`):**
  - `dataset_name`: `ESCO ICT + India IT Alignment` (`version_tag = v1.2.1`)
  - Active counts verified directly in SQLite: **`88` occupations**, **`979` skills**, **`5,365` occupation-skill relations**, **`0` missing IT categories**, and **`0` job_vacancies** (reference data cleanly isolated).

---

## 3. Defects Caught & Fixed During Phase 2 Verification

1. **Failed-Login Lockout Rollback (`auth.py`):** Raising `AuthenticationError` inside `with transaction(db_path)` rolled back `failed_login_attempts` and failure audit events. Fixed by committing inside `transaction()` before raising pending auth errors.
2. **Audit JSON Corruption on Redaction (`audit.py`):** Regex replacement after `json.dumps()` caused `JSONDecodeError` on URLs/keys containing brackets/quotes. Fixed by recursively sanitizing dictionary keys and strings prior to serialization.
3. **Corrupt Backup Exception Type (`backup.py`):** Corrupted non-SQLite files raised raw `sqlite3.DatabaseError`. Fixed by catching `sqlite3.DatabaseError` and raising `BackupVerificationError`.
4. **Stale Session FK Violation in Audit Logging (`audit.py`):** After self-account deletion, passing the deleted user object into a denied check triggered an FK failure on `audit_logs.user_id`. Fixed by verifying `user_id` existence in `users` before inserting into `audit_logs` (falling back to `NULL` while preserving `actor_username`).

---

## 4. Full Verification Evidence

Executed after all Phase 2 code edits:

```text
Command: Set-Location "c:\Users\muaaz\Career Lens\careerlens_app"; & ".\.venv\Scripts\ruff.exe" check .; & ".\.venv\Scripts\python.exe" -m pytest -v --tb=short --cov=src --cov-report=term-missing

All checks passed!
============================= test session starts =============================
collected 30 items

tests/integration/test_database_schema.py      4 passed
tests/integration/test_dataset_ingestion.py    4 passed
tests/integration/test_repositories.py         3 passed
tests/security/test_auth_audit_and_backup.py   7 passed
tests/unit/test_config_and_logging.py         10 passed
tests/unit/test_scaffold.py                    2 passed

TOTAL coverage: 88% (1,320 statements, 154 missed)
  - constants.py, db/connection.py, db/schema.py, security/audit.py: 100%
  - config.py: 97% | db/repositories.py: 96% | data_pipeline/ingestor.py: 96%
  - security/backup.py: 96% | security/auth.py: 93% | data_pipeline/validators.py: 91%
  - security/logging_utils.py: 91% | data_pipeline/esco_loader.py: 43% (HTTP fetcher verified live via CLI)

============================= 30 passed in 8.63s ==============================
```

---

## 5. Remaining Limitations & Next Phase Readiness

- `fetch_esco_ict_snapshot()` in `esco_loader.py` (`43%` unit-test coverage) was verified live against `ec.europa.eu` via `scripts/ingest_datasets.py --fetch-esco` rather than a mocked HTTP unit test.
- Ready to begin **Phase 3 – Core AI Features** (resume upload validation, PDF/TXT parsing, empty/scanned detection, skill/experience/education extraction, TF-IDF + skill-gap matching, and explainability) upon user approval.
