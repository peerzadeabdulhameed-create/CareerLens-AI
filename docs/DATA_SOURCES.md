# CareerLens AI — Data Sources & Provenance

## 1. Active Reference Taxonomy (`careerlens_app/data/`)
- **Raw Snapshot (Immutable):** `data/raw/esco_v1_2_1_ict_raw.json` (`1,741,571` B)
- **Processed Active Bundle:** `data/processed/india_it_taxonomy_v1.json` (`2,332,741` B)
- **Source Classification:** European Skills, Competences, Qualifications and Occupations (**ESCO `v1.2.1`**)
- **License & Attribution:** **CC BY 4.0** (European Union / ESCO) + India NCO-2015 4-digit ISCO-08 crosswalk alignment
- **Verified Database Counts:**
  - `18` India IT Categories
  - `88` Active IT Occupations
  - `979` Standardized IT Skills
  - `5,365` Essential / Optional Occupation-Skill Relations
- **IT Classification & Filtering Rules (`src/careerlens/data_pipeline/validators.py`):**
  - Only ICT/digital ISCO-08 groups (`1330`, `25xx`, `35xx`, `2166`) and explicit verified categories belonging to the 18 permitted India IT categories are accepted.
  - Non-IT industries are rejected by `strict_mode=True` Pydantic & allowlist validators.
  - Duplicate occupation titles, occupation codes, and duplicate skill codes are deduplicated cleanly before staging.

## 2. Preserved Historical Reference Snapshot (`CareerLens-AI/`)
- `CareerLens-AI/data/processed/jobs_clean.csv` (`3,007` rows, English **ESCO `v1.1.1`** derived from `tabiya-tech/tabiya-open-dataset` per `CareerLens-AI/data/ESCO_SOURCE.md`) is preserved untouched as read-only historical baseline.
- Raw Tabiya CSVs (`data/esco_source/` and `data/esco_occupations.csv`) are not present on disk in `CareerLens-AI/` (excluded by `.gitignore`) and Tabiya's separate CSV conversion license stays marked `"Not verified"` per historical docs.

## 3. strict Data Category Separation
CareerLens AI never represents ESCO occupation profiles as live employer job vacancies. Reference taxonomies stay strictly isolated in `occupations` / `skills` / `occupation_skill_map`, while external vacancies populate `job_vacancies` only from verified API feeds.
