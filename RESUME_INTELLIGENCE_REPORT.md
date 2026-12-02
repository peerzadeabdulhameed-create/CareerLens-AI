# CareerLens AI — Resume & Skills Intelligence Upgrade Report

## 1. Executive Summary

The **Resume & Skills** experience ([views/resume_view.py](file:///C:/Users/muaaz/Career%20Lens/careerlens_app/views/resume_view.py)) and its underlying parsing, extraction, matching, and improvement modules have been upgraded into a clean, student-friendly SaaS Resume Intelligence workspace aligned with the CareerLens AI design system and reference design.

- **UI & Workflow Simplification:** Replaced dense technical tables and database jargon (`Normalized IT Skills`, `Experience Signals`, `Internal Completeness Score`, `Before & After Structural Statement Patterns`) with plain, student-friendly labels (`Your Skills`, `Work Experience`, `Internships`, `Your Projects`, `Certifications`, `Resume Completeness`, `Suggested Improvements`, `Improve Your Resume`) and moved deep research metadata into a collapsed `Advanced Analysis (Detailed View)` section.
- **4-Stage Guided Flow & Workspace:** Clear `1. Upload → 2. Understand → 3. Improve → 4. Explore Careers` journey indicator, compact active-file status bar (`My_Resume.pdf · Replace Resume`), 4 organized tabs (`Resume Overview`, `My Skills`, `Improve Resume`, `Career Matches`), and an accompanying right-hand `Resume Preview` panel with expandable raw extracted text and direct `Explore Career Matches →` CTA.
- **6 Extraction & Scoring Root-Cause Fixes:** Resolved all 6 reported NLP/data inconsistencies across word counts, missing section states, inflated experience spans, merged certifications, grouped project detection, and parent-child skill hierarchy matching.

---

## 2. Extraction & Intelligence Bug Fixes (Root Causes Resolved)

| Issue | Root Cause Found | Fix Implemented | File(s) Modified |
|---|---|---|---|
| **Inconsistent word counts (`372` vs `384`)** | `resume_parser.py` tokenized via regex (splitting `Node.js` / version numbers) while `intelligence.py` split on whitespace. | Added canonical `count_words()` (`len(text.strip().split())`) and unified both parser storage and UI/intelligence reporting onto one source of truth. | `src/careerlens/nlp/resume_parser.py`, `src/careerlens/nlp/intelligence.py`, `views/resume_view.py` |
| **Detected sections reported missing** | `_rebuild_extraction_model()` dropped `sections_detected`, `certifications`, and `projects`, leaving `intelligence.py` with empty section sets; Markdown (`##`) and bulleted headings were also missed. | Added `_clean_heading_candidate()` in `segment_resume_lines()`, expanded header aliases (`Internships`, `Academic & Personal Projects`, `Training & Certifications`), and updated `_rebuild_extraction_model(ext, resume_text=...)` to restore full section/project/certification context. | `src/careerlens/nlp/skill_extractor.py`, `views/recommendations_view.py`, `views/dashboard_view.py` |
| **Experience miscalculation (`2.8 yrs` including projects/degrees/overlaps)** | All detected year ranges could accumulate without interval merging or strict separation from academic/project dates. | Excluded `education`, `projects`, and `certifications` lines plus degree/capstone keywords from experience math; merged overlapping `(start_ym, end_ym)` intervals; separated `full_time_months`, `internship_months`, and `freelance_months`. | `src/careerlens/nlp/skill_extractor.py` |
| **Merged certifications on one line** | Multi-issuer lines (`AWS | NPTEL · Coursera`) were kept as a single string. | Added `_split_certification_entries()` splitting cleanly on pipes, semicolons, middots, bullets, and issuer boundaries (`AWS`, `Azure`, `Google`, `NPTEL`, `Coursera`, `Udemy`, `Oracle`, etc.). | `src/careerlens/nlp/skill_extractor.py` |
| **Poor project grouping** | Project lines were clipped individually rather than grouped into project blocks with detected stack tags. | Added `ExtractedProject` and `extract_structured_projects()` grouping titles, time periods, inline stacks, bullet summaries, and metric flags. | `src/careerlens/nlp/skill_extractor.py` |
| **Parent skill `"computer programming"` marked missing** | `CareerMatcher._score_profile` checked only exact `skill_code`/`canonical_label` matches. | Added `_HIERARCHY_PARENTS` (`computer programming`, `database management systems`, `use databases`) + `_skill_matches_with_hierarchy()` so coding languages and SQL DBs satisfy parent expectations honestly. | `src/careerlens/nlp/matcher.py` |

Additionally added bounding-box multi-column PDF layout reconstruction (`_extract_page_text_layout_aware`) via `pdfplumber` in `resume_parser.py` so two-column resumes read left-to-right column order instead of interleaving lines across columns.

---

## 3. UI & Feature Upgrades

1. **Before vs. After Experience:**
   - **Pre-Upload State:** Frosted lavender dropzone card with floating 3D document card (`assets/resume_3d_card.webp`, 17 KB WebP), explicit `.pdf`/`.txt` (5 MB max) guidance, and honest scanned-PDF notice.
   - **Post-Analysis State:** Compact file bar (`PDF/TXT · Size · Analyzed Date ✓ · Replace Resume`), expandable history switcher & deletion controls (`cl_resume_history_select`, `cl_delete_resume_btn`).
2. **Tab 1 — `Resume Overview`:**
   - Animated SVG `Resume Completeness` ring (`XX / 100`, `Strong` / `Good` / `Fair` rating, concise summary, and explicit non-ATS disclaimer).
   - 3 concise metrics (`Detected Skills`, `Target Role Readiness`, `Best Matching Career`).
   - `Your Skills` badge strip, `Top Improvements for Your Resume`, structured summary cards (`Education`, `Work Experience`, `Internships`, `Your Projects`, `Certifications`), and experience stage selector (`Student` / `Fresher` / `Experienced`).
3. **Tab 2 — `My Skills`:**
   - Search box + student-friendly category filter across 9 categories (`Programming Languages`, `Frontend Development`, `Backend Development`, `Databases`, `AI and Machine Learning`, `Cloud and DevOps`, `Developer Tools`, `Core Computer Science`, `Professional Skills`).
   - Visual distinction between auto-detected lavender badges and `✓ user_confirmed` badges, expandable original resume evidence drawer, add/remove controls, and **Confirm Skills & Update Career Matches** button triggering SQLite skill updates (`update_resume_extracted_skills`) and immediate career re-ranking (`recalculate_recommendations_for_resume`).
4. **Tab 3 — `Improve Resume`:**
   - Interactive `Resume Verification Checklist` (`Complete`, `Needs improvement`, `Could not verify`, `Optional`) with student/fresher fairness credit so students without full-time jobs are not unfairly penalized.
   - Priority improvements (`High`, `Medium`, `Optional`) showing What is missing, Why it matters, How to improve, and context-grounded Before/After patterns.
   - Consent-gated `Optional AI Writing Helper` (`generate_ai_resume_rewrite`) with honest local pattern fallback and zero fabrication.
   - Secondary `Check Against a Job Description (Optional)` expander strictly separated from CareerLens ESCO career matching.
5. **Tab 4 — `Career Matches` & Collapsed `Advanced Analysis (Detailed View)`:**
   - Top 3 matched roles with direct workflow buttons (`Explore`, `Skill Gap`, `Roadmap`, `Ask Coach`).
   - Collapsed `Advanced Analysis (Detailed View)` preserving canonical word count, ESCO labels, skill codes, confidence levels, match basis, and extraction metadata.

---

## 4. Verification Summary

- **Lint (`ruff check .`):** `All checks passed!` (`0` errors).
- **Full Test Suite (`pytest -v --tb=short --cov=src --cov-report=term-missing`):** `89 passed in 390.47s (0:06:30)` (`0` failed, `0` skipped, `90%` statement coverage across `6,058` statements), including new unit/integration coverage in `tests/unit/test_resume_intelligence_upgrade.py` and updated `tests/integration/test_streamlit_task2_views.py` + `tests/e2e/test_ui_task2_playwright.py`.
- **Browser & Responsive Visual Check (Headless Chromium):**
  - Desktop (`1440×900`) verified across pre-upload, `Resume Overview`, `My Skills`, `Improve Resume`, `Career Matches`, and `Resume Preview`.
  - Mobile (`375×812`) verified with `MOBILE_OVERFLOW: False`, `CONSOLE_ERRORS: []`, and `PAGE_ERRORS: []`.
