# CareerLens AI — Data Dictionary

## 1. Strict `18` India IT Taxonomy Categories (`it_categories`)
1. `Software Development`
2. `Python Development`
3. `Java Development`
4. `Web Development`
5. `Full Stack Development`
6. `Frontend Development`
7. `Backend Development`
8. `Data Analytics`
9. `Data Science`
10. `Artificial Intelligence`
11. `Machine Learning`
12. `Cloud Computing`
13. `DevOps`
14. `Cybersecurity`
15. `Database Administration`
16. `Networking`
17. `Software Testing and QA`
18. `UI/UX Design`

## 2. Core Data Entities & Field Semantics

| Entity | Field | Type / Constraint | Meaning |
| :--- | :--- | :--- | :--- |
| `occupations` | `isco_group` | Text (`1330`, `2166`, `25xx`, `35xx`) | Standard ISCO-08 occupational group allowlisted to ICT/digital domains. |
| `occupations` | `nco_2015_code` | Nullable Text | Crosswalk to Government of India NCO-2015 classification where applicable. |
| `occupation_skill_map` | `relation_type` | `essential` \| `optional` | ESCO distinction between core mandatory skills and optional growth skills. |
| `resumes` | `extraction_status` | `success` \| `empty_or_scanned` \| `failed` | Parser outcome distinguishing blank/image PDFs (`empty_or_scanned`) cleanly. |
| `resume_extractions` | `overall_confidence` | `high` \| `medium` \| `low` \| `none` | Deterministic confidence tier derived from extractable words & taxonomy matches. |
| `career_recommendations` | `overall_match_score` | Float (`0.0–100.0`) | Weighted alignment score (`0.55*Essential + 0.20*Optional + 0.25*TFIDF`), **not** hiring probability. |
| `job_vacancies` | `salary_verified` | Boolean (`0` \| `1`) | `1` only for explicitly advertised INR pay (`salary_is_predicted == 0`); predicted pay stays `0`. |
| `user_career_profiles` | `weekly_study_hours` | Int (`1–60`) | Weekly learning budget used for deterministic roadmap week estimation. |
| `learning_roadmap_items` | `status` | `not_started` \| `in_progress` \| `completed` | User-tracked milestone state preserved on roadmap regeneration. |
| `skill_assessments` | `average_score` | Float (`1.0–5.0`) | Mean Likert score across 5 competency prompts (self-reported only). |
