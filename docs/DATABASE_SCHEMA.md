# CareerLens AI — Database Schema (`24` Tables)

Engine: SQLite 3 (`PRAGMA journal_mode = WAL`, `PRAGMA foreign_keys = ON`), defined in [`src/careerlens/db/schema.py`](../src/careerlens/db/schema.py).

## Table Inventory

1. **`users`**: Core user accounts (`id`, `username` UNIQUE, `email` UNIQUE, `full_name`, `password_hash`, `role` CHECK `('user', 'admin')`, `is_active`, `failed_login_attempts`, `locked_until`, timestamps).
2. **`user_privacy_preferences`**: Owner-scoped consent (`consent_resume_storage`, `consent_analytics_aggregation`, `consent_external_ai`) and `retention_days` (`1–3650`), `ON DELETE CASCADE`.
3. **`resumes`**: Uploaded `.pdf`/`.txt` metadata (`user_id` FK CASCADE, `original_filename`, UUID `stored_filename`, `file_size_bytes`, `sha256_hash`, `extracted_text`, `word_count`, `extraction_status` CHECK `('success', 'empty_or_scanned', 'failed')`, warnings JSON).
4. **`resume_extractions`**: Structured skills, experience tenure range/snippets, education JSON, and `overall_confidence` (`high`/`medium`/`low`/`none`).
5. **`dataset_versions`**: Versioned reference taxonomies (`dataset_name`, `source_name`, `source_url`, `license_name`, `version_tag`, `checksum_sha256`, `validation_status` CHECK `('staged', 'active', 'rejected', 'archived')`).
6. **`it_categories`**: Strict `18` Indian IT sector categories seeded idempotently via `seed_it_categories()`.
7. **`occupations`**: Normalized IT occupation profiles (`dataset_version_id` FK CASCADE, `occupation_code`, `isco_group`, `nco_2015_code`, `title`, `alt_labels_json`, `description`, `category_id` FK).
8. **`skills`**: Standardized ESCO skills (`dataset_version_id` FK CASCADE, `skill_code`, `preferred_label`, `alt_labels_json`, `skill_type`, `reuse_level`, `description`).
9. **`occupation_skill_map`**: Many-to-many occupation-skill relationships (`relation_type` CHECK `('essential', 'optional')`, `weight > 0`).
10. **`career_recommendations`**: Per-resume ranked career recommendations (`tfidf_similarity`, `essential_coverage`, `optional_coverage`, `overall_match_score`, skill gap lists & explainability JSON).
11. **`job_vacancies`**: Cached external job listings strictly isolated from reference taxonomy (`provider_name` CHECK `('adzuna', 'jooble', 'remotive', 'jobsforce')`, `dedup_hash`, `city`, `salary_verified`, `salary_is_predicted`, `redirect_url`, TTL `expires_at`).
12. **`job_search_cache`**: Query cache mapping `(provider_name, query_hash)` to returned external job IDs and TTL timestamps.
13. **`api_usage_log`**: Provider HTTP telemetry (`provider_name`, `endpoint`, `http_status`, `latency_ms`, `success`, `error_code`, `requested_at`).
14. **`audit_logs`**: Security & authorization trail (`user_id` ON DELETE SET NULL so audit trail survives user deletion, `action`, `resource_type`, `status` CHECK `('success', 'failure', 'denied')`, `details_json`).
15. **`backup_history`**: Metadata and SHA-256 digests of verified database snapshots.
16. **`user_career_profiles`**: Saved target IT domain (`target_category_name`), preferred India hub, work mode, experience stage, weekly study budget (`1–60` hrs), self-assessed skills JSON, and career goal note.
17. **`learning_roadmap_items`**: Persisted 2-phase personalized learning milestones keyed by `(user_id, occupation_id, skill_name)` tracking `priority_tier` (`essential`/`optional`), `estimated_hours`, `status` (`not_started`/`in_progress`/`completed`), and user study `notes`.
18. **`skill_assessments`**: Completed domain-organized self-assessments (`category_name`, `responses_json`, `average_score` `1.0–5.0`, `strengths_json`, `improvement_areas_json`, `assessed_skills_json`, `disclaimer_note`).
19. **`readiness_history`**: Historical Career Readiness Score (`0–100`) snapshots with per-factor breakdowns (`required_cov`, `optional_cov`, `project_score`, `experience_score`, `completeness_score`).
20. **`saved_jobs`**: User-saved verified job listings deduplicated per user by `(user_id, dedup_hash)`.
21. **`job_applications`**: Personal application pipeline tracker (`Saved`, `Applied`, `Interview scheduled`, `Offer received`, `Rejected`) with notes & timestamps.
22. **`interview_practice_logs`**: Practiced interview prompts, question types (`technical`/`hr`/`project`/`coding`), self-confidence ratings (`1–5`), and notes.
23. **`user_notifications`**: Persistent actionable workspace alerts (`notif_key`, `severity`, `is_read`).
24. **`ai_coach_messages`**: User-scoped AI Career Coach chat history and provider/context provenance.

## Schema Upgrade Strategy
`init_database()` is safe and idempotent: existing data is preserved across upgrades, `_upgrade_additive_columns()` safely adds `consent_external_ai`, and `_upgrade_provider_check_constraints()` safely migrates pre-existing `job_vacancies` / `job_search_cache` tables to include `'jobsforce'` inside a single atomic transaction without dropping user records.
