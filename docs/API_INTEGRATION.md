# CareerLens AI — External Job API Integration

## Provider Matrix & Verified Behavior

| Provider | Adapter File | Auth Required | Scope & Normalization | Current Live Status |
| :--- | :--- | :--- | :--- | :--- |
| **JobsForce India** | [`src/careerlens/providers/jobsforce.py`](../src/careerlens/providers/jobsforce.py) | **None** (Free public API) | Queries `GET https://jobsforceindia.com/api/public/v1/jobs` (`category=IT`, `120` req/min limit). Preserves `hiring.display` for `agency` listings (`"confidential client"`), converts advertised monthly INR pay cleanly to verified annual figures (`salary_is_predicted=0`). | **Verified Live** (`HTTP 200` on `/developers`, `/openapi.json`, `/api/public/v1/jobs`, `/api/public/v1/catalog`) + mocked error tests |
| **Remotive** | [`src/careerlens/providers/remotive.py`](../src/careerlens/providers/remotive.py) | **None** (Zero-key remote) | Filters strictly to IT categories (`software-development`, `data`, `devops`, `ai`, `qa`, `design`) and India/APAC/Worldwide locations; enforces `>= 6h` SQLite cache (`<= 4` daily fetches). | **Verified Live & Mocked** |
| **Adzuna India** | [`src/careerlens/providers/adzuna.py`](../src/careerlens/providers/adzuna.py) | `ADZUNA_APP_ID` + `ADZUNA_APP_KEY` | Suppresses predicted salaries (`salary_is_predicted == 1`). | **Mocked Verified / Live BLOCKED BY EXTERNAL DEPENDENCY** (no credentials committed) |
| **Jooble India** | [`src/careerlens/providers/jooble.py`](../src/careerlens/providers/jooble.py) | `JOOBLE_API_KEY` | Strips HTML snippets, normalizes Indian cities, scrubs API key from exceptions/logs. | **Mocked Verified / Live BLOCKED BY EXTERNAL DEPENDENCY** (no credentials committed) |

## Resilience, Caching & Deduplication (`providers/manager.py`)
- **TTL Caching:** `job_search_cache` stores SHA-256 query fingerprints mapped to normalized `job_vacancies` rows (`job_cache_ttl_seconds`, default `6h`).
- **Cross-Provider Dedup:** SHA-256 over normalized `(title, company_name, city)` removes duplicates cleanly.
- **Safety Fallbacks:** Unconfigured feeds return `unconfigured_fallback` without synthetic rows; HTTP `429`, timeouts, or malformed JSON trigger `ProviderRateLimitError` / `ProviderTimeoutError` / `ProviderResponseError` logged to `api_usage_log` and fall back to cached listings if present.
- **Candidate Skill Overlap:** `score_vacancy_skill_overlap` scores vacancy titles/snippets against the candidate's verified skills using token boundaries.
