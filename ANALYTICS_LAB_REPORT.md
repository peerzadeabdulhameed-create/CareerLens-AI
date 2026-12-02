# CareerLens AI — Advanced Career Intelligence Analytics Lab Report

## 1. Executive Summary
The **Career Analytics** module (`views/analytics_view.py`, `src/careerlens/analytics/charts.py`, `src/careerlens/analytics/advanced_charts.py`) has been upgraded into a 5-tab **Advanced Career Intelligence Analytics Lab**, preserving every working Phase 1–7 capability, the `88`-role / `979`-skill / `18`-domain ESCO + NCO-2015 reference dataset (`data/careerlens.db`), and the exact recommendation alignment formula (`55%` Essential + `20%` Optional + `25%` TF-IDF).

## 2. Implemented Interactive Visualizations & Calculation Methodologies

| # | Visualization | Workspace Tab | Data Source | Calculation & Rules |
| :-: | :--- | :--- | :--- | :--- |
| **1** | **Alignment Score Waterfall Chart** (`build_alignment_waterfall_figure`) | Career Overview | `career_recommendations` | Displays exact additive reconciliation: `0.55*100*essential_coverage + 0.20*100*optional_coverage + 0.25*100*tfidf_similarity = overall_match_score`. |
| **2** | **Explainable Score Decomposition** (`build_score_decomposition_figure`) | Career Overview | `career_recommendations` | Horizontal stacked bars across Top-K roles (`Essential 55%`, `Optional 20%`, `TF-IDF 25%`) with bottom legend to prevent title collisions. |
| **3** | **Matched vs. Missing Skill Counts** (`build_skill_gap_comparison_figure`) | Career Overview | `career_recommendations` | Compares Matched Essential, Missing Essential, Matched Optional, Missing Optional counts per role. |
| **4** | **IT Reference Taxonomy Distribution** (`build_category_distribution_figure`) | Career Overview | `occupations`, `it_categories` | Counts all `88` active ESCO/NCO reference occupations across the `18` strict India IT domains. |
| **5** | **Skill Category Coverage Radar (%)** (`build_skill_coverage_radar_pct_figure`) | Skill Intelligence | `occupation_skill_map`, `resume_extractions`, `user_career_profiles` | Plots exact `0–100%` detected coverage per category against target role requirements; labeled explicitly as keyword overlap, not proficiency. |
| **6** | **Career × Skill Matrix Heatmap** (`build_career_skill_heatmap_figure`) | Skill Intelligence | `occupations`, `skills`, `occupation_skill_map` | Encodes `-1` (Missing Essential), `0` (Not Required), `1` (Missing Optional), `2` (Matched Optional), `3` (Matched Essential) with category filter + inspectable CSV evidence table. |
| **7** | **Career Knowledge Network** (`build_enhanced_knowledge_graph_figure`) | Career Path Explorer | `occupations`, `skills`, `learning_resources` | Interactive zoomable/pannable Plotly network linking Target Role, Essential/Optional skills, Related Career Paths & verified Learning Resource nodes with node status filters. |
| **8** | **Career Path Sankey Diagram** (`build_career_path_sankey_figure`) | Career Path Explorer | `career_recommendations`, `classify_skill_category` | 3-stage flow `Detected Skills -> Skill Category -> Matching Career Roles` weighted by actual documented overlap counts. |
| **9** | **Optional 3D Career Comparison** (`build_3d_career_comparison_figure`) | Career Path Explorer | `career_recommendations`, `job_vacancies` | Toggle-gated `go.Scatter3d` (`Alignment x Missing Essential x Observed Listings`) alongside accessible 2D Opportunity Matrix. Zero Three.js dependencies. |
| **10** | **Career Readiness Progress Timeline** (`build_readiness_timeline_figure`) | Learning Progress | `readiness_history`, `learning_roadmap_items`, `skill_assessments` | Plots actual persisted historical readiness snapshots, required/optional coverage %, assessment scores & completed milestone counts without fabricating history. |
| **11** | **Learning Progress Sunburst** (`build_learning_progress_sunburst_figure`) | Learning Progress | `learning_roadmap_items` | Hierarchical `Career Goal -> Skill Category -> Skill -> Milestone Status` (`Completed`, `In Progress`, `Pending`) sized by persisted `estimated_hours`. |
| **12** | **Interactive India IT Job Map** (`build_india_it_job_map_figure`) | Market Intelligence | `job_vacancies` (filtered) | `go.Scattergeo` map showing verified listing counts across Indian IT cities with verified coordinates (`Bengaluru`, `Hyderabad`, `Pune`, `Chennai`, `Mumbai`, `Delhi NCR`, etc.). |
| **13** | **IT Skill Demand Treemap** (`build_skill_demand_treemap_figure`) | Market Intelligence | `job_vacancies`, `skills` | `Skill Category -> IT Skill` sized strictly by mentions in filtered genuine vacancies; reports sample size & latest sync timestamp. |
| **14** | **Career Opportunity Matrix** (`build_career_opportunity_matrix_figure`) | Market Intelligence | `career_recommendations`, `job_vacancies` | Bubble chart (`X = Alignment 0–100`, `Y = Observed Demand %`, `Size = Listing Count`, `Color = Domain`). |
| **15** | **City Counts, Work Mode Pie, Experience Tiers & Verified INR Pay** | Market Intelligence | `job_vacancies` | Preserved live market visuals strictly suppressing predicted/unverified/non-INR compensation bounds. |

## 3. Workspace Organization, Filters & Exports
- **Shared Top Bar:** User-scoped Resume selector, Target IT Career Role selector, Roles-to-Compare slider (gracefully hidden when `<= 3` roles exist), and Analysis Timestamp.
- **5 Organized Tabs:** `Career Overview`, `Skill Intelligence`, `Career Path Explorer`, `Learning Progress`, `Market Intelligence` — each rendering clean empty states when prerequisites (resumes, roadmaps, cached vacancies, verified salaries) are absent.
- **Market Filters:** Domain/Keyword, City, Experience Tier (`All`, `Internship / Fresher`, `Experienced`), and Work Type (`All`, `Remote`, `Onsite / Hybrid`).
- **Scoped Chart Exports:** Every chart includes user-scoped **Export Chart CSV** (`st.download_button`) and native **Plotly PNG Toolbar Export** (`scale=2`).

## 4. Verification Screenshots & Visual Fixes
- Inspected Desktop (`analytics_lab_overview.png`, `analytics_lab_skills.png`) and Mobile (`analytics_lab_mobile.png`, `ANALYTICS_MOBILE_OVERFLOW=False`) renders in headless Chromium.
- Identified and fixed a top legend collision on `Explainable Alignment Score Decomposition (Points out of 100)` by relocating horizontal legends cleanly below the x-axis (`y=-0.24`, `b=76`) and verified zero overlap on re-capture.

## 5. Verification Results (Run After Final Edit)
- **Lint (`.\.venv\Scripts\ruff.exe check .`):** `All checks passed!` (`0` errors).
- **Full Pytest Suite (`.\.venv\Scripts\python.exe -m pytest -v --tb=short --cov=src --cov-report=term-missing`):**
  - **`80 passed in 139.07s`** (`0` failed, `0` skipped)
  - **Code Coverage:** **`90%`** across `5,220` statements (`src/careerlens/analytics/advanced_charts.py`: **`97%`** across `402` statements; `src/careerlens/analytics/charts.py`: **`91%`**).
  - Covers empty/incomplete data, numerical waterfall reconciliation against `career_recommendations`, small (`<= 3`) vs full (`88`) datasets, all 5 tabs & interactive filters, cross-user data isolation, Playwright desktop & mobile checks.

## 6. Remaining Limitations & Dependencies
- **Server-Side PNG Button (`kaleido`):** `kaleido` is not installed in the workspace `.venv`, so PNG export runs cleanly client-side via Plotly's built-in modebar camera icon (`toImage`) alongside direct server-generated CSV downloads via `st.download_button`.
- **External APIs Without User Keys (`BLOCKED` Live Calls):** Adzuna/Jooble feeds require keys in `.env` / `.streamlit/secrets.toml`; zero-key `JobsForce India` and `Remotive` operate live cleanly.
- **Cold-Start / Single Snapshot History:** Readiness Timeline plots actual saved DB snapshots honestly and shows a single baseline point until additional visits, assessments, or resume updates create more snapshots.
