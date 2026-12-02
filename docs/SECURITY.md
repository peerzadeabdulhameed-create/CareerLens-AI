# CareerLens AI — Security & Privacy Architecture

## Implemented Controls

1. **Authentication & Lockout (`src/careerlens/security/auth.py`):**
   - Passwords hashed exclusively with **Argon2id** (`argon2-cffi`); plaintext passwords are never logged or stored.
   - Registration enforces unique lowercase usernames, valid email syntax, minimum `10`-character mixed complexity passwords, and assigns `role = 'user'` unconditionally.
   - `5` consecutive failed login attempts lock an account for `15` minutes; invalid logins return generic error text (`"Invalid credentials."`).
   - Admin bootstrap occurs only via `scripts/create_admin.py` or controlled env bootstrap (`CAREERLENS_ADMIN_BOOTSTRAP_*`), never hardcoded defaults.

2. **Authorization & User Isolation (`RBAC` + `IDOR`):**
   - `app.py` configures dynamic `st.navigation()` routes based on SQLite-resolved role.
   - Every view re-checks `require_page_access()`, and every user-owned repository (`resumes`, `resume_extractions`, `user_career_profiles`, `learning_roadmap_items`, `skill_assessments`, `privacy_preferences`) calls `require_owner_or_admin()` and audits denied cross-user attempts (`idor_denied` / `rbac_denied`).

3. **Upload, Query & Rendering Safety:**
   - **Uploads (`upload_guard.py`):** Strict `5 MB` cap, `.pdf` (`%PDF-`) / `.txt` verification, path sanitization, and UUID-renamed local disk storage. Raw resumes remain local and are never transmitted to external job APIs.
   - **SQL Injection Defense:** 100% parameterized SQLite `?` queries; dynamic identifier builders restricted to static allowlists (`schema.py`, `repositories.py`).
   - **XSS Safety (`ui/components.py`):** All dynamic text rendered in HTML passes through `html.escape(..., quote=True)` (`esc()`); outbound links validate `http`/`https` schemes via `is_valid_http_url()`.

4. **Secret Management & Auditability:**
   - `.env` and `.streamlit/secrets.toml` are `.gitignore`d; `logging_utils.py` filters registered secrets and masks user emails.
   - `backup.py` writes atomic online `sqlite3.Connection.backup()` files with SHA-256 digests and integrity/FK verification.
   - *Limitation:* Intended as a local/academic web application without external SSO, HTTPS termination, automated email password reset, or third-party penetration testing.
