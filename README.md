# CareerLens AI

An AI-powered, **India-focused IT career analysis and job recommendation platform** built with **Python 3.12**, **Streamlit**, **SQLite (WAL mode)**, **scikit-learn**, and **Plotly**.

CareerLens AI evaluates uploaded resumes (`.pdf` and `.txt`) against standardized Indian IT occupations across **18 strict IT categories**, blends resume skills with self-assessed skills and user career preferences (`user_career_profiles`), provides mathematically validated TF-IDF + cosine similarity and essential/optional skill-gap scoring, generates SQLite-persisted personalized learning roadmaps (`learning_roadmap_items`), visualizes interactive Career Knowledge Graphs and analytics, supports AI Career Coach, Interview Studio, and Internships discovery, enforces Argon2id authentication and RBAC/IDOR security, and queries verified job feeds scored by candidate skill overlap without fabricating vacancies or predicted salary figures.

---

## Core Architecture & Integrity Guarantees

1. **Strict India IT Scope (18 Categories):** Software Development, Python Development, Java Development, Web Development, Full Stack Development, Frontend Development, Backend Development, Data Analytics, Data Science, Artificial Intelligence, Machine Learning, Cloud Computing, DevOps, Cybersecurity, Database Administration, Networking, Software Testing and QA, and UI/UX Design.
2. **Strict Separation of Reference Data vs. Live Jobs:**
   - **Reference Taxonomy** (`occupations`, `skills`, `occupation_skill_map` backed by ESCO `v1.2.1` + O*NET `31.0` IT + NCO-2015 alignment, `v2.0.0`) stays completely isolated from live external job listings (`job_vacancies`).
   - Unconfigured or unavailable job APIs trigger transparent fallback notices (`unconfigured_fallback` / `provider_error_fallback`) with zero synthetic cards.
3. **Strict Verified-Salary Policy:** Predicted salaries (`salary_is_predicted == 1`) and unparsed text compensation are suppressed (`Salary not verified / omitted`) and excluded from salary analytics.
4. **Honest PDF Processing:** Text PDFs extract via `pypdf` with `pdfplumber` layout fallback. Blank or scanned image-only PDFs report `empty_or_scanned` explicitly without fake OCR guessing.
5. **Security & Privacy:** Argon2id hashing, 5-attempt / 15-minute lockout, parameterized SQL queries (`?`), upload magic-byte + 5 MB limits + UUID filenames, secret-redacted logging & audit trails, JSON personal data export, and online SHA-256 verified SQLite snapshots.

---

## Quick Start (Local & Cross-Platform)

### 1. Create Virtual Environment & Install Dependencies
```bash
python -m venv .venv
# Linux/macOS: source .venv/bin/activate
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

*(Optional, for automated tests and Chromium Playwright E2E checks)*
```bash
pip install -r requirements-dev.txt
playwright install chromium
```

### 2. Configure Optional Credentials
Copy `.env.example` to `.env` or `.streamlit/secrets.toml.example` to `.streamlit/secrets.toml` to enable optional external services:
- **Google Gemini AI Career Coach:** `GEMINI_API_KEY`, `GEMINI_MODEL`
- **Live Indian Job Feeds:** `ADZUNA_APP_ID`, `ADZUNA_APP_KEY`, `JOOBLE_API_KEY`
- **Remote Code Execution Sandbox (Interview Studio):** `CODE_SANDBOX_URL` (or `[sandbox].url` in secrets)

Never commit `.env` or `.streamlit/secrets.toml`. Without external keys, CareerLens AI still operates deterministically with zero-key public feeds (**JobsForce India**, **Remotive**, **Unstop**, and company ATS feeds) and transparent fallback notices for AI Coach and remote code execution.

### 3. Automatic Database Initialization & Dataset Ingestion
No private database is committed to Git. On first launch, `app.py` automatically initializes the SQLite schema (`data/careerlens.db`) and ingests the shipped India IT Taxonomy v2.0.0 (`data/processed/india_it_taxonomy_v2.json`, built from `data/raw/esco_v1_2_1_ict_raw.json` and `data/raw/onet_31_0_it_snapshot.json`) cleanly. You can also run ingestion manually:

```bash
python scripts/ingest_datasets.py
```

### 4. Bootstrap an Administrator Account (Optional)
Public signup inside the UI creates standard `user` accounts only. Provision an admin account locally via CLI:

```bash
python scripts/create_admin.py --username admin --email admin@example.in --full-name "System Administrator"
```

### 5. Run the Application
```bash
streamlit run app.py
```

---

## Deploying to Streamlit Community Cloud

1. Push your target branch to GitHub and select **`app.py`** as the Main file path (`Python 3.12` via `.python-version`).
2. Add optional secrets in **App Settings → Secrets** using the format from `.streamlit/secrets.toml.example`:
   - `[gemini]` (`api_key`, `model`)
   - `[adzuna]` (`app_id`, `app_key`)
   - `[jooble]` (`api_key`)
   - `[sandbox]` (`url`)
3. **Persistence Note:** Streamlit Community Cloud uses an ephemeral container filesystem — local SQLite (`data/careerlens.db`) and uploaded files reset whenever the container restarts or redeploys. For persistent multi-user production storage, configure an external database backend.

---

## Database Backup & Verification CLI

Create, verify, or restore checksum-verified SQLite snapshots (`sqlite3.Connection.backup()` + `PRAGMA integrity_check` + `PRAGMA foreign_key_check`):

```powershell
& ".\.venv\Scripts\python.exe" scripts\backup_db.py --create
& ".\.venv\Scripts\python.exe" scripts\backup_db.py --verify backups\<backup_filename>.db
& ".\.venv\Scripts\python.exe" scripts\backup_db.py --restore backups\<backup_filename>.db --sha256 <expected_sha256>
```

---

## Automated Lint, Tests & Coverage Verification

Run static lint checks and the full `pytest` suite (unit, integration, SQLite/security, Streamlit `AppTest`, and Chromium Playwright desktop/mobile E2E tests):

```powershell
& ".\.venv\Scripts\ruff.exe" check .
& ".\.venv\Scripts\python.exe" -m pytest -v --tb=short --cov=src --cov-report=term-missing
```

---

## Project Layout

```text
CareerLens-AI/
├── .streamlit/              # Light theme config & secrets template
├── assets/                  # Stylesheet (styles.css), SVG/PNG logos, company logos & WebP assets
├── backups/                 # Checksummed SQLite snapshots (.gitignored)
├── data/                    # ESCO/O*NET raw & processed taxonomy, SQLite DB & UUID uploads (.gitignored)
├── scripts/                 # CLI tools (ingest_datasets.py, create_admin.py, manage_local_accounts.py, backup_db.py)
├── src/careerlens/          # Core Python packages (config, db, security, data_pipeline, nlp, providers, analytics, ui)
├── views/                   # Streamlit modules (auth, onboarding, dashboard, resume, recommendations, roadmap, coach, interview, jobs, internships, analytics, admin, privacy, docs)
├── tests/                   # unit/, integration/, security/, and Playwright e2e/ suites
├── app.py                   # Programmatic st.navigation RBAC entrypoint
├── requirements.txt         # Runtime dependencies for Streamlit Community Cloud
└── requirements-dev.txt     # Testing, lint, and Playwright verification dependencies
```
