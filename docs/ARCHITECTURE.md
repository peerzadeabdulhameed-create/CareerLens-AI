# CareerLens AI — System Architecture

## Overview
CareerLens AI is a modular **Python 3.12 + Streamlit + SQLite (WAL mode)** Career Intelligence Platform scoped strictly to **India's Information Technology sector** (`18` categories in `src/careerlens/constants.py`).

## Architectural Layers (`src/careerlens/` & `views/`)

1. **Configuration & Security Layer (`config.py`, `security/`):**
   - `config.py`: Pydantic-validated `AppSettings` reading environment variables -> `.env` -> `.streamlit/secrets.toml` with `SecretStr` masking and relative path normalization.
   - `security/auth.py`: Argon2id hashing (`argon2-cffi`), strict username/email/password rules (`MIN_PASSWORD_LENGTH = 10`), 5-attempt/15-minute lockout, server-side RBAC (`require_admin`, `require_owner_or_admin`), and user-only public signup.
   - `security/upload_guard.py`: 5 MB cap, `.pdf`/`%PDF-` and UTF-8/CP1252 `.txt` validation, path traversal stripping, UUID filenames.
   - `security/audit.py` & `security/logging_utils.py`: Redacted logs and immutable security audit events.
   - `security/backup.py`: Online `sqlite3.Connection.backup()`, SHA-256 verification, integrity & FK checks, and safe restore.

2. **Database & Repository Layer (`db/`):**
   - `db/connection.py`: SQLite connections with `PRAGMA journal_mode = WAL`, `PRAGMA foreign_keys = ON`, `busy_timeout = 5000`.
   - `db/schema.py`: Normalized **18-table** schema (`EXPECTED_TABLES`) plus safe idempotent upgrades and 18-category seeding.
   - `db/repositories.py`: Strictly parameterized SQL repositories enforcing IDOR/RBAC access checks, taxonomy quality audits, JSON personal data export, and account deletion cascade.

3. **Data Engineering & NLP Layer (`data_pipeline/`, `nlp/`):**
   - `data_pipeline/`: Immutable `data/raw/esco_v1_2_1_ict_raw.json`, ISCO-08 IT allowlist validation (`validators.py`), and staged-to-active version activation (`ingestor.py`).
   - `nlp/resume_parser.py`: Text PDF extraction (`pypdf` + `pdfplumber` fallback) & `.txt` decoding; explicit `empty_or_scanned` warning when selectable text is absent (no fake OCR).
   - `nlp/skill_extractor.py`: Boundary-safe token matching (`C`, `R`, `Go`, `ML`), ESCO `altLabels` + IT alias normalization, conservative experience/degree parsing, and `merge_self_assessed_skills`.
   - `nlp/assessment.py`: Structured 5-track IT competency self-assessment with deterministic average score, strengths (`>= 4`), focus areas (`<= 2`), and self-report disclaimers.
   - `nlp/matcher.py`: Validated `scikit-learn` TF-IDF + L2 cosine similarity + weighted essential/optional skill-gap scoring (`0.55` Essential / `0.20` Optional / `0.25` TF-IDF).
   - `nlp/roadmap.py`: Deterministic ESCO-grounded 2-phase learning roadmaps + strictly separated verified external documentation links.

4. **External Providers, Analytics & Light UI (`providers/`, `analytics/`, `ui/`, `views/`):**
   - `providers/`: Verified provider adapters (`jobsforce.py`, `remotive.py`, `adzuna.py`, `jooble.py`) coordinated by `JobSearchManager` with SQLite TTL caching, SHA-256 deduplication, daily rate caps, and candidate skill-overlap scoring.
   - `analytics/charts.py`: Light-themed Plotly figures (skill-gap stack, 0–100 score breakdown, category distribution, Career Knowledge Graph radial map, and strict verified-INR salary gates).
   - `views/` & `app.py`: Clean white/slate/purple UI (`assets/styles.css`, `.streamlit/config.toml`), split-screen `"Discover. Plan. Grow."` authentication (`views/auth_view.py`), programmatic RBAC `st.navigation()` routing, and `@st.fragment` / `@st.cache_resource` / `@st.cache_data` optimizations.
