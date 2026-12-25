"""Dual-backend schema DDL, idempotent initialization, and 18-category seeding."""

from __future__ import annotations

import sqlite3

from careerlens.constants import IT_CATEGORIES
from careerlens.db.connection import (
    DbConnection,
    DbTarget,
    clear_table_columns_cache,
    is_postgres_connection,
    is_postgres_target,
    transaction,
)

EXPECTED_TABLES: tuple[str, ...] = (
    "users",
    "user_privacy_preferences",
    "resumes",
    "resume_extractions",
    "dataset_versions",
    "it_categories",
    "occupations",
    "skills",
    "occupation_skill_map",
    "career_recommendations",
    "job_vacancies",
    "job_search_cache",
    "api_usage_log",
    "audit_logs",
    "backup_history",
    "user_career_profiles",
    "learning_roadmap_items",
    "skill_assessments",
    "readiness_history",
    "saved_jobs",
    "job_applications",
    "interview_practice_logs",
    "interview_sessions",
    "interview_turns",
    "coding_submissions",
    "user_notifications",
    "ai_coach_messages",
    "user_approval_history",
    "system_settings",
    "admin_notifications",
    "auth_events",
    "password_reset_tokens",
    "learning_resources",
)

_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL UNIQUE,
        email TEXT NOT NULL UNIQUE,
        full_name TEXT NOT NULL,
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('user', 'admin')),
        is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
        approval_status TEXT NOT NULL DEFAULT 'approved'
            CHECK (approval_status IN ('pending', 'approved', 'rejected', 'suspended')),
        approved_by_user_id INTEGER NULL REFERENCES users(id) ON DELETE SET NULL,
        approved_at TEXT NULL,
        approval_note TEXT NOT NULL DEFAULT '',
        mfa_secret TEXT NULL,
        mfa_enabled INTEGER NOT NULL DEFAULT 0 CHECK (mfa_enabled IN (0, 1)),
        failed_login_attempts INTEGER NOT NULL DEFAULT 0 CHECK (failed_login_attempts >= 0),
        locked_until TEXT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        last_login_at TEXT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS user_privacy_preferences (
        user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        consent_resume_storage INTEGER NOT NULL DEFAULT 1
            CHECK (consent_resume_storage IN (0, 1)),
        consent_analytics_aggregation INTEGER NOT NULL DEFAULT 1
            CHECK (consent_analytics_aggregation IN (0, 1)),
        consent_external_ai INTEGER NOT NULL DEFAULT 0
            CHECK (consent_external_ai IN (0, 1)),
        retention_days INTEGER NOT NULL DEFAULT 90 CHECK (retention_days > 0),
        updated_at TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS resumes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        original_filename TEXT NOT NULL,
        stored_filename TEXT NOT NULL UNIQUE,
        storage_bucket TEXT NULL,
        storage_object_key TEXT NULL,
        file_ext TEXT NOT NULL CHECK (file_ext IN ('.pdf', '.txt')),
        mime_type TEXT NOT NULL,
        file_size_bytes INTEGER NOT NULL CHECK (file_size_bytes > 0),
        sha256_hash TEXT NOT NULL,
        extracted_text TEXT,
        word_count INTEGER NOT NULL DEFAULT 0 CHECK (word_count >= 0),
        extraction_status TEXT NOT NULL
            CHECK (extraction_status IN ('success', 'empty_or_scanned', 'failed')),
        extraction_warnings_json TEXT NOT NULL DEFAULT '[]',
        uploaded_at TEXT NOT NULL
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_resumes_user_uploaded
        ON resumes(user_id, uploaded_at DESC);
    """,
    """
    CREATE TABLE IF NOT EXISTS resume_extractions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        resume_id INTEGER NOT NULL REFERENCES resumes(id) ON DELETE CASCADE,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        extracted_skills_json TEXT NOT NULL,
        experience_years_min REAL NULL,
        experience_years_max REAL NULL,
        experience_snippets_json TEXT NOT NULL DEFAULT '[]',
        education_json TEXT NOT NULL DEFAULT '[]',
        overall_confidence TEXT NOT NULL
            CHECK (overall_confidence IN ('high', 'medium', 'low', 'none')),
        extractor_version TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_extractions_resume
        ON resume_extractions(resume_id, created_at DESC);
    """,
    """
    CREATE TABLE IF NOT EXISTS dataset_versions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        dataset_name TEXT NOT NULL,
        source_name TEXT NOT NULL,
        source_url TEXT NOT NULL,
        license_name TEXT NOT NULL,
        version_tag TEXT NOT NULL,
        record_count INTEGER NOT NULL CHECK (record_count >= 0),
        checksum_sha256 TEXT NOT NULL,
        validation_status TEXT NOT NULL
            CHECK (validation_status IN ('staged', 'active', 'rejected', 'archived')),
        validation_summary_json TEXT NOT NULL,
        published_at TEXT NULL,
        ingested_at TEXT NOT NULL,
        activated_at TEXT NULL,
        ingested_by_user_id INTEGER NULL REFERENCES users(id) ON DELETE SET NULL,
        UNIQUE (dataset_name, version_tag, checksum_sha256)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS it_categories (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        slug TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL UNIQUE,
        description TEXT NOT NULL,
        display_order INTEGER NOT NULL UNIQUE
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS occupations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        dataset_version_id INTEGER NOT NULL
            REFERENCES dataset_versions(id) ON DELETE CASCADE,
        occupation_code TEXT NOT NULL,
        isco_group TEXT NOT NULL,
        nco_2015_code TEXT NULL,
        title TEXT NOT NULL,
        alt_labels_json TEXT NOT NULL DEFAULT '[]',
        description TEXT NOT NULL,
        category_id INTEGER NOT NULL REFERENCES it_categories(id),
        source_attribution TEXT NOT NULL,
        career_domain TEXT NOT NULL DEFAULT '',
        role_origin TEXT NOT NULL DEFAULT 'official_occupation'
            CHECK (role_origin IN ('official_occupation', 'careerlens_specialization')),
        profile_metadata_json TEXT NOT NULL DEFAULT '{}',
        is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
        UNIQUE (dataset_version_id, occupation_code)
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_occupations_category_active
        ON occupations(category_id, is_active);
    """,
    """
    CREATE TABLE IF NOT EXISTS skills (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        dataset_version_id INTEGER NOT NULL
            REFERENCES dataset_versions(id) ON DELETE CASCADE,
        skill_code TEXT NOT NULL,
        preferred_label TEXT NOT NULL,
        alt_labels_json TEXT NOT NULL DEFAULT '[]',
        skill_type TEXT NOT NULL
            CHECK (skill_type IN ('knowledge', 'skill/competence', 'tool_tech')),
        reuse_level TEXT NULL,
        description TEXT NULL,
        source_attribution TEXT NOT NULL,
        UNIQUE (dataset_version_id, skill_code)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS occupation_skill_map (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        dataset_version_id INTEGER NOT NULL
            REFERENCES dataset_versions(id) ON DELETE CASCADE,
        occupation_id INTEGER NOT NULL REFERENCES occupations(id) ON DELETE CASCADE,
        skill_id INTEGER NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
        relation_type TEXT NOT NULL CHECK (relation_type IN ('essential', 'optional')),
        weight REAL NOT NULL DEFAULT 1.0 CHECK (weight > 0),
        UNIQUE (occupation_id, skill_id)
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_occ_skill_lookup
        ON occupation_skill_map(occupation_id, relation_type);
    """,
    """
    CREATE TABLE IF NOT EXISTS career_recommendations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        resume_id INTEGER NOT NULL REFERENCES resumes(id) ON DELETE CASCADE,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        occupation_id INTEGER NOT NULL REFERENCES occupations(id) ON DELETE CASCADE,
        tfidf_similarity REAL NOT NULL,
        essential_coverage REAL NOT NULL,
        optional_coverage REAL NOT NULL,
        overall_match_score REAL NOT NULL,
        matched_skills_json TEXT NOT NULL,
        missing_essential_skills_json TEXT NOT NULL,
        missing_optional_skills_json TEXT NOT NULL,
        explanation_json TEXT NOT NULL,
        model_version TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_rec_resume_score
        ON career_recommendations(resume_id, overall_match_score DESC);
    """,
    """
    CREATE TABLE IF NOT EXISTS job_vacancies (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        provider_name TEXT NOT NULL
            CHECK (provider_name IN ('adzuna', 'jooble', 'remotive', 'jobsforce', 'greenhouse', 'lever', 'ashby', 'unstop', 'company_feeds')),
        external_job_id TEXT NOT NULL,
        dedup_hash TEXT NOT NULL,
        title TEXT NOT NULL,
        company_name TEXT NOT NULL,
        location_raw TEXT NOT NULL,
        city TEXT NULL,
        state TEXT NULL,
        country TEXT NOT NULL DEFAULT 'India',
        is_remote INTEGER NOT NULL DEFAULT 0 CHECK (is_remote IN (0, 1)),
        category_tag TEXT NULL,
        description_snippet TEXT NOT NULL,
        salary_min REAL NULL,
        salary_max REAL NULL,
        salary_currency TEXT NULL,
        salary_period TEXT NULL,
        salary_is_predicted INTEGER NULL
            CHECK (salary_is_predicted IS NULL OR salary_is_predicted IN (0, 1)),
        salary_verified INTEGER NOT NULL DEFAULT 0 CHECK (salary_verified IN (0, 1)),
        contract_type TEXT NULL,
        posted_at TEXT NULL,
        redirect_url TEXT NOT NULL,
        raw_payload_hash TEXT NOT NULL,
        fetched_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
        UNIQUE (provider_name, external_job_id)
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_vacancies_dedup
        ON job_vacancies(dedup_hash);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_vacancies_city
        ON job_vacancies(city, is_active);
    """,
    """
    CREATE TABLE IF NOT EXISTS job_search_cache (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        provider_name TEXT NOT NULL
            CHECK (provider_name IN ('adzuna', 'jooble', 'remotive', 'jobsforce', 'greenhouse', 'lever', 'ashby', 'unstop', 'company_feeds')),
        query_hash TEXT NOT NULL,
        query_params_json TEXT NOT NULL,
        result_count INTEGER NOT NULL CHECK (result_count >= 0),
        vacancy_ids_json TEXT NOT NULL,
        fetched_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        UNIQUE (provider_name, query_hash)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS api_usage_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        provider_name TEXT NOT NULL,
        endpoint TEXT NOT NULL,
        http_status INTEGER NULL,
        latency_ms INTEGER NULL,
        success INTEGER NOT NULL CHECK (success IN (0, 1)),
        error_code TEXT NULL,
        requested_at TEXT NOT NULL
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_api_usage_provider_time
        ON api_usage_log(provider_name, requested_at DESC);
    """,
    """
    CREATE TABLE IF NOT EXISTS audit_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NULL REFERENCES users(id) ON DELETE SET NULL,
        actor_username TEXT NOT NULL,
        action TEXT NOT NULL,
        resource_type TEXT NOT NULL,
        resource_id TEXT NULL,
        status TEXT NOT NULL CHECK (status IN ('success', 'failure', 'denied')),
        details_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_audit_created
        ON audit_logs(created_at DESC);
    """,
    """
    CREATE TABLE IF NOT EXISTS backup_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        backup_filename TEXT NOT NULL UNIQUE,
        backup_path TEXT NOT NULL,
        sha256_hash TEXT NOT NULL,
        size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
        verified_restore INTEGER NOT NULL DEFAULT 0 CHECK (verified_restore IN (0, 1)),
        created_by_user_id INTEGER NULL REFERENCES users(id) ON DELETE SET NULL,
        created_at TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS user_career_profiles (
        user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        target_category_name TEXT NULL,
        preferred_city TEXT NOT NULL DEFAULT 'Bengaluru',
        remote_preference TEXT NOT NULL DEFAULT 'hybrid'
            CHECK (remote_preference IN ('onsite', 'hybrid', 'remote', 'any')),
        experience_level TEXT NOT NULL DEFAULT 'fresher'
            CHECK (experience_level IN ('student', 'fresher', 'junior', 'mid', 'senior')),
        weekly_study_hours INTEGER NOT NULL DEFAULT 10
            CHECK (weekly_study_hours >= 1 AND weekly_study_hours <= 60),
        self_assessed_skills_json TEXT NOT NULL DEFAULT '[]',
        career_goal_note TEXT NOT NULL DEFAULT '',
        onboarding_completed INTEGER NOT NULL DEFAULT 0 CHECK (onboarding_completed IN (0, 1)),
        onboarding_user_type TEXT NULL,
        updated_at TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS learning_roadmap_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        occupation_id INTEGER NOT NULL REFERENCES occupations(id) ON DELETE CASCADE,
        resume_id INTEGER NULL REFERENCES resumes(id) ON DELETE SET NULL,
        skill_code TEXT NULL,
        skill_name TEXT NOT NULL,
        skill_type TEXT NOT NULL DEFAULT 'knowledge',
        priority_tier TEXT NOT NULL CHECK (priority_tier IN ('essential', 'optional')),
        phase_order INTEGER NOT NULL DEFAULT 1 CHECK (phase_order >= 1),
        estimated_hours INTEGER NOT NULL DEFAULT 8
            CHECK (estimated_hours >= 1 AND estimated_hours <= 500),
        guidance_text TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'not_started'
            CHECK (status IN ('not_started', 'in_progress', 'completed')),
        notes TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE (user_id, occupation_id, skill_name)
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_roadmap_user_occ
        ON learning_roadmap_items(user_id, occupation_id, phase_order ASC);
    """,
    """
    CREATE TABLE IF NOT EXISTS skill_assessments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        category_name TEXT NOT NULL,
        responses_json TEXT NOT NULL,
        average_score REAL NOT NULL CHECK (average_score >= 1.0 AND average_score <= 5.0),
        strengths_json TEXT NOT NULL DEFAULT '[]',
        improvement_areas_json TEXT NOT NULL DEFAULT '[]',
        assessed_skills_json TEXT NOT NULL DEFAULT '[]',
        disclaimer_note TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_assessments_user_created
        ON skill_assessments(user_id, created_at DESC);
    """,
    """
    CREATE TABLE IF NOT EXISTS readiness_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        resume_id INTEGER NULL REFERENCES resumes(id) ON DELETE SET NULL,
        occupation_id INTEGER NULL REFERENCES occupations(id) ON DELETE SET NULL,
        readiness_score REAL NOT NULL CHECK (readiness_score >= 0.0 AND readiness_score <= 100.0),
        required_cov REAL NOT NULL DEFAULT 0.0,
        optional_cov REAL NOT NULL DEFAULT 0.0,
        project_score REAL NOT NULL DEFAULT 0.0,
        experience_score REAL NOT NULL DEFAULT 0.0,
        completeness_score REAL NOT NULL DEFAULT 0.0,
        explanation_json TEXT NOT NULL DEFAULT '{}',
        computed_at TEXT NOT NULL
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_readiness_user_time
        ON readiness_history(user_id, computed_at DESC);
    """,
    """
    CREATE TABLE IF NOT EXISTS saved_jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        provider_name TEXT NOT NULL,
        external_job_id TEXT NOT NULL,
        dedup_hash TEXT NOT NULL,
        title TEXT NOT NULL,
        company_name TEXT NOT NULL,
        location_raw TEXT NOT NULL,
        is_remote INTEGER NOT NULL DEFAULT 0 CHECK (is_remote IN (0, 1)),
        category_tag TEXT NULL,
        redirect_url TEXT NOT NULL,
        salary_text TEXT NOT NULL DEFAULT 'Salary not verified / omitted',
        skill_match_pct REAL NOT NULL DEFAULT 0.0,
        created_at TEXT NOT NULL,
        UNIQUE (user_id, dedup_hash)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS job_applications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        saved_job_id INTEGER NULL REFERENCES saved_jobs(id) ON DELETE SET NULL,
        job_title TEXT NOT NULL,
        company_name TEXT NOT NULL,
        location_raw TEXT NOT NULL DEFAULT 'India',
        source_name TEXT NOT NULL,
        redirect_url TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'Saved' CHECK (
            status IN ('Saved', 'Applied', 'Interview scheduled', 'Offer received', 'Rejected')
        ),
        notes TEXT NOT NULL DEFAULT '',
        applied_at TEXT NULL,
        updated_at TEXT NOT NULL
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_apps_user_updated
        ON job_applications(user_id, updated_at DESC);
    """,
    """
    CREATE TABLE IF NOT EXISTS interview_practice_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        occupation_id INTEGER NULL REFERENCES occupations(id) ON DELETE SET NULL,
        role_title TEXT NOT NULL,
        question_type TEXT NOT NULL
            CHECK (question_type IN ('technical', 'coding', 'hr', 'behavioral', 'project', 'company')),
        question_text TEXT NOT NULL,
        completed INTEGER NOT NULL DEFAULT 1 CHECK (completed IN (0, 1)),
        confidence_rating INTEGER NOT NULL DEFAULT 3 CHECK (confidence_rating BETWEEN 1 AND 5),
        user_notes TEXT NOT NULL DEFAULT '',
        practiced_at TEXT NOT NULL
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_interview_user_time
        ON interview_practice_logs(user_id, practiced_at DESC);
    """,
    """
    CREATE TABLE IF NOT EXISTS interview_sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        occupation_id INTEGER NULL REFERENCES occupations(id) ON DELETE SET NULL,
        role_title TEXT NOT NULL,
        experience_level TEXT NOT NULL DEFAULT 'fresher',
        category TEXT NOT NULL DEFAULT 'technical'
            CHECK (category IN ('technical', 'coding', 'hr', 'behavioral', 'project', 'company')),
        status TEXT NOT NULL DEFAULT 'active'
            CHECK (status IN ('active', 'paused', 'completed', 'ended')),
        question_limit_seconds INTEGER NOT NULL DEFAULT 180 CHECK (question_limit_seconds BETWEEN 30 AND 1800),
        total_questions INTEGER NOT NULL DEFAULT 5 CHECK (total_questions BETWEEN 1 AND 20),
        answered_count INTEGER NOT NULL DEFAULT 0 CHECK (answered_count >= 0),
        elapsed_seconds INTEGER NOT NULL DEFAULT 0 CHECK (elapsed_seconds >= 0),
        avg_score REAL NOT NULL DEFAULT 0.0,
        final_report_json TEXT NOT NULL DEFAULT '{}',
        started_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        completed_at TEXT NULL
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_interview_sessions_user_time
        ON interview_sessions(user_id, id DESC);
    """,
    """
    CREATE TABLE IF NOT EXISTS interview_turns (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id INTEGER NOT NULL REFERENCES interview_sessions(id) ON DELETE CASCADE,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        turn_index INTEGER NOT NULL CHECK (turn_index >= 1),
        category TEXT NOT NULL DEFAULT 'technical',
        focus_topic TEXT NOT NULL DEFAULT '',
        difficulty TEXT NOT NULL DEFAULT 'medium',
        question_text TEXT NOT NULL,
        answer_text TEXT NOT NULL,
        input_mode TEXT NOT NULL DEFAULT 'text' CHECK (input_mode IN ('text', 'voice')),
        time_spent_seconds INTEGER NOT NULL DEFAULT 0 CHECK (time_spent_seconds >= 0),
        timed_out INTEGER NOT NULL DEFAULT 0 CHECK (timed_out IN (0, 1)),
        score REAL NOT NULL DEFAULT 0.0 CHECK (score >= 0 AND score <= 100),
        technical_accuracy REAL NOT NULL DEFAULT 0.0 CHECK (technical_accuracy >= 0 AND technical_accuracy <= 100),
        relevance_score REAL NOT NULL DEFAULT 0.0 CHECK (relevance_score >= 0 AND relevance_score <= 100),
        clarity_score REAL NOT NULL DEFAULT 0.0 CHECK (clarity_score >= 0 AND clarity_score <= 100),
        strengths_json TEXT NOT NULL DEFAULT '[]',
        missing_points_json TEXT NOT NULL DEFAULT '[]',
        suggested_answer TEXT NOT NULL DEFAULT '',
        improvement_tips_json TEXT NOT NULL DEFAULT '[]',
        evaluation_source TEXT NOT NULL DEFAULT 'local_rubric',
        evaluation_note TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_interview_turns_session
        ON interview_turns(session_id, turn_index ASC);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_interview_turns_user
        ON interview_turns(user_id, id DESC);
    """,
    """
    CREATE TABLE IF NOT EXISTS coding_submissions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        problem_id TEXT NOT NULL,
        language TEXT NOT NULL CHECK (language IN ('python', 'java', 'sql', 'dsa')),
        difficulty TEXT NOT NULL CHECK (difficulty IN ('easy', 'medium', 'hard')),
        title TEXT NOT NULL,
        action_type TEXT NOT NULL CHECK (action_type IN ('run', 'submit')),
        submitted_code TEXT NOT NULL,
        execution_status TEXT NOT NULL
            CHECK (execution_status IN ('passed', 'failed', 'error', 'unavailable')),
        passed_tests INTEGER NOT NULL DEFAULT 0 CHECK (passed_tests >= 0),
        total_tests INTEGER NOT NULL DEFAULT 0 CHECK (total_tests >= 0),
        error_message TEXT NOT NULL DEFAULT '',
        results_json TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_coding_subs_user_time
        ON coding_submissions(user_id, id DESC);
    """,
    """
    CREATE TABLE IF NOT EXISTS user_notifications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        notif_key TEXT NOT NULL,
        title TEXT NOT NULL,
        message TEXT NOT NULL,
        severity TEXT NOT NULL DEFAULT 'info' CHECK (severity IN ('info', 'warning', 'success')),
        target_url_path TEXT NOT NULL DEFAULT '',
        is_read INTEGER NOT NULL DEFAULT 0 CHECK (is_read IN (0, 1)),
        created_at TEXT NOT NULL,
        UNIQUE (user_id, notif_key)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS ai_coach_messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        conversation_id TEXT NOT NULL DEFAULT 'default',
        conversation_title TEXT NOT NULL DEFAULT 'Career Coaching Session',
        role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
        provider_name TEXT NOT NULL,
        message_text TEXT NOT NULL,
        used_context_json TEXT NOT NULL DEFAULT '{}',
        visual_payload_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL DEFAULT ''
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_coach_user_time
        ON ai_coach_messages(user_id, id ASC);
    """,
    """
    CREATE TABLE IF NOT EXISTS user_approval_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        target_user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        actor_user_id INTEGER NULL REFERENCES users(id) ON DELETE SET NULL,
        actor_username TEXT NOT NULL,
        previous_status TEXT NOT NULL,
        new_status TEXT NOT NULL
            CHECK (new_status IN ('pending', 'approved', 'rejected', 'suspended')),
        reason TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_approval_hist_user
        ON user_approval_history(target_user_id, created_at DESC);
    """,
    """
    CREATE TABLE IF NOT EXISTS system_settings (
        setting_key TEXT PRIMARY KEY,
        setting_value TEXT NOT NULL,
        updated_by_user_id INTEGER NULL REFERENCES users(id) ON DELETE SET NULL,
        updated_at TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS admin_notifications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        notif_key TEXT NOT NULL UNIQUE,
        title TEXT NOT NULL,
        message TEXT NOT NULL,
        severity TEXT NOT NULL DEFAULT 'info' CHECK (severity IN ('info', 'warning', 'success')),
        target_user_id INTEGER NULL REFERENCES users(id) ON DELETE CASCADE,
        is_read INTEGER NOT NULL DEFAULT 0 CHECK (is_read IN (0, 1)),
        created_at TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS auth_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NULL REFERENCES users(id) ON DELETE SET NULL,
        identifier_masked TEXT NOT NULL,
        portal TEXT NOT NULL DEFAULT 'user' CHECK (portal IN ('user', 'admin', 'any')),
        event_type TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('success', 'failure', 'denied')),
        reason TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    );
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_auth_events_time
        ON auth_events(created_at DESC);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_auth_events_type_ident_time
        ON auth_events(event_type, identifier_masked, created_at DESC);
    """,
    """
    CREATE TABLE IF NOT EXISTS password_reset_tokens (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        token_hash TEXT NOT NULL UNIQUE,
        issued_by_user_id INTEGER NULL REFERENCES users(id) ON DELETE SET NULL,
        channel TEXT NOT NULL DEFAULT 'admin_token' CHECK (channel IN ('admin_token', 'email_otp')),
        target_email_hash TEXT NULL,
        attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
        max_attempts INTEGER NOT NULL DEFAULT 5 CHECK (max_attempts > 0),
        verified_at TEXT NULL,
        reset_proof_hash TEXT NULL,
        expires_at TEXT NOT NULL,
        used_at TEXT NULL,
        created_at TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS learning_resources (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        skill_keyword TEXT NOT NULL UNIQUE,
        resource_label TEXT NOT NULL,
        resource_url TEXT NOT NULL,
        resource_type TEXT NOT NULL DEFAULT 'official_docs',
        updated_by_user_id INTEGER NULL REFERENCES users(id) ON DELETE SET NULL,
        updated_at TEXT NOT NULL
    );
    """,
)


def _upgrade_provider_check_constraints(conn: sqlite3.Connection) -> None:
    """Safely add newer providers ('ashby', 'unstop', etc.) to CHECK constraints."""
    migrations = {
        "job_vacancies": """
            CREATE TABLE job_vacancies__new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                provider_name TEXT NOT NULL
                    CHECK (provider_name IN ('adzuna', 'jooble', 'remotive', 'jobsforce', 'greenhouse', 'lever', 'ashby', 'unstop', 'company_feeds')),
                external_job_id TEXT NOT NULL,
                dedup_hash TEXT NOT NULL,
                title TEXT NOT NULL,
                company_name TEXT NOT NULL,
                location_raw TEXT NOT NULL,
                city TEXT NULL,
                state TEXT NULL,
                country TEXT NOT NULL DEFAULT 'India',
                is_remote INTEGER NOT NULL DEFAULT 0 CHECK (is_remote IN (0, 1)),
                category_tag TEXT NULL,
                description_snippet TEXT NOT NULL,
                salary_min REAL NULL,
                salary_max REAL NULL,
                salary_currency TEXT NULL,
                salary_period TEXT NULL,
                salary_is_predicted INTEGER NULL
                    CHECK (salary_is_predicted IS NULL OR salary_is_predicted IN (0, 1)),
                salary_verified INTEGER NOT NULL DEFAULT 0 CHECK (salary_verified IN (0, 1)),
                contract_type TEXT NULL,
                posted_at TEXT NULL,
                redirect_url TEXT NOT NULL,
                raw_payload_hash TEXT NOT NULL,
                fetched_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
                apply_url TEXT NOT NULL DEFAULT '',
                work_mode TEXT NOT NULL DEFAULT 'unspecified',
                employment_type TEXT NOT NULL DEFAULT 'unspecified',
                experience_tier TEXT NOT NULL DEFAULT 'unspecified',
                experience_min_years REAL NULL,
                experience_max_years REAL NULL,
                education_req TEXT NULL,
                required_skills_json TEXT NOT NULL DEFAULT '[]',
                preferred_skills_json TEXT NOT NULL DEFAULT '[]',
                valid_through TEXT NULL,
                last_verified_at TEXT NULL,
                availability_status TEXT NOT NULL DEFAULT 'active',
                city_aliases_json TEXT NOT NULL DEFAULT '[]',
                company_domain TEXT NULL,
                compensation_status TEXT NOT NULL DEFAULT 'not_disclosed',
                compensation_type TEXT NOT NULL DEFAULT 'unknown',
                compensation_raw_text TEXT NOT NULL DEFAULT '',
                compensation_source TEXT NOT NULL DEFAULT '',
                stipend_monthly_inr REAL NULL,
                eligible_degrees_json TEXT NOT NULL DEFAULT '[]',
                eligible_branches_json TEXT NOT NULL DEFAULT '[]',
                eligible_grad_years_json TEXT NOT NULL DEFAULT '[]',
                current_academic_year TEXT NULL,
                min_cgpa REAL NULL,
                university_nomination_required INTEGER NULL,
                duration_text TEXT NULL,
                start_date_text TEXT NULL,
                application_deadline TEXT NULL,
                safety_status TEXT NOT NULL DEFAULT 'no_fee_unverified_portal',
                safety_flags_json TEXT NOT NULL DEFAULT '[]',
                fee_status TEXT NOT NULL DEFAULT 'unknown',
                UNIQUE (provider_name, external_job_id)
            );
        """,
        "job_search_cache": """
            CREATE TABLE job_search_cache__new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                provider_name TEXT NOT NULL
                    CHECK (provider_name IN ('adzuna', 'jooble', 'remotive', 'jobsforce', 'greenhouse', 'lever', 'ashby', 'unstop', 'company_feeds')),
                query_hash TEXT NOT NULL,
                query_params_json TEXT NOT NULL,
                result_count INTEGER NOT NULL CHECK (result_count >= 0),
                vacancy_ids_json TEXT NOT NULL,
                fetched_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                UNIQUE (provider_name, query_hash)
            );
        """,
    }
    for table_name, create_sql in migrations.items():
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?;",
            (table_name,),
        ).fetchone()
        if row is None or "'unstop'" in str(row["sql"] or ""):
            continue
        cols = [r["name"] for r in conn.execute(f"PRAGMA table_info({table_name});").fetchall()]
        col_list = ", ".join(cols)
        conn.execute(create_sql)
        conn.execute(
            f"INSERT INTO {table_name}__new ({col_list}) SELECT {col_list} FROM {table_name};"  # noqa: S608
        )
        conn.execute(f"DROP TABLE {table_name};")
        conn.execute(f"ALTER TABLE {table_name}__new RENAME TO {table_name};")
        if table_name == "job_vacancies":
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_vacancies_dedup ON job_vacancies(dedup_hash);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_vacancies_city ON job_vacancies(city, is_active);"
            )

    int_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'interview_practice_logs';"
    ).fetchone()
    if int_row is not None and "'behavioral'" not in str(int_row["sql"] or ""):
        conn.execute(
            """
            CREATE TABLE interview_practice_logs__new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                occupation_id INTEGER NULL REFERENCES occupations(id) ON DELETE SET NULL,
                role_title TEXT NOT NULL,
                question_type TEXT NOT NULL
                    CHECK (question_type IN ('technical', 'coding', 'hr', 'behavioral', 'project', 'company')),
                question_text TEXT NOT NULL,
                completed INTEGER NOT NULL DEFAULT 1 CHECK (completed IN (0, 1)),
                confidence_rating INTEGER NOT NULL DEFAULT 3 CHECK (confidence_rating BETWEEN 1 AND 5),
                user_notes TEXT NOT NULL DEFAULT '',
                practiced_at TEXT NOT NULL
            );
            """
        )
        conn.execute(
            """
            INSERT INTO interview_practice_logs__new (
                id, user_id, occupation_id, role_title, question_type, question_text,
                completed, confidence_rating, user_notes, practiced_at
            )
            SELECT
                id, user_id, occupation_id, role_title, question_type, question_text,
                completed, confidence_rating, user_notes, practiced_at
            FROM interview_practice_logs;
            """
        )
        conn.execute("DROP TABLE interview_practice_logs;")
        conn.execute("ALTER TABLE interview_practice_logs__new RENAME TO interview_practice_logs;")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_interview_user_time "
            "ON interview_practice_logs(user_id, practiced_at DESC);"
        )


def seed_it_categories(conn: DbConnection) -> int:
    """Idempotently upsert the strict 18 India IT categories into it_categories."""
    rows = [(cat.slug, cat.name, cat.description, cat.display_order) for cat in IT_CATEGORIES]
    conn.executemany(
        """
        INSERT INTO it_categories (slug, name, description, display_order)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(slug) DO UPDATE SET
            name = excluded.name,
            description = excluded.description,
            display_order = excluded.display_order;
        """,
        rows,
    )
    return len(rows)


def get_table_names(conn: DbConnection) -> list[str]:
    """Return all user-defined public table names sorted alphabetically."""
    if is_postgres_connection(conn):
        from careerlens.db.pg_schema import get_pg_table_names

        return get_pg_table_names(conn)  # type: ignore[arg-type]
    cursor = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
        "ORDER BY name;"
    )
    return [row["name"] for row in cursor.fetchall()]


def _upgrade_additive_columns(conn: sqlite3.Connection) -> None:
    """Safely add non-destructive Phase 6 & Phase 7 columns to existing user tables."""
    pref_cols = {
        r["name"] for r in conn.execute("PRAGMA table_info(user_privacy_preferences);").fetchall()
    }
    if pref_cols and "consent_external_ai" not in pref_cols:
        conn.execute(
            "ALTER TABLE user_privacy_preferences "
            "ADD COLUMN consent_external_ai INTEGER NOT NULL DEFAULT 0 "
            "CHECK (consent_external_ai IN (0, 1));"
        )

    user_cols = {r["name"] for r in conn.execute("PRAGMA table_info(users);").fetchall()}
    if not user_cols:
        return

    added_approval = False
    if "approval_status" not in user_cols:
        conn.execute(
            "ALTER TABLE users ADD COLUMN approval_status TEXT NOT NULL DEFAULT 'approved' "
            "CHECK (approval_status IN ('pending', 'approved', 'rejected', 'suspended'));"
        )
        added_approval = True
    if "approved_by_user_id" not in user_cols:
        conn.execute(
            "ALTER TABLE users ADD COLUMN approved_by_user_id INTEGER NULL "
            "REFERENCES users(id) ON DELETE SET NULL;"
        )
    if "approved_at" not in user_cols:
        conn.execute("ALTER TABLE users ADD COLUMN approved_at TEXT NULL;")
    if "approval_note" not in user_cols:
        conn.execute("ALTER TABLE users ADD COLUMN approval_note TEXT NOT NULL DEFAULT '';")
    if "mfa_secret" not in user_cols:
        conn.execute("ALTER TABLE users ADD COLUMN mfa_secret TEXT NULL;")
    if "mfa_enabled" not in user_cols:
        conn.execute(
            "ALTER TABLE users ADD COLUMN mfa_enabled INTEGER NOT NULL DEFAULT 0 "
            "CHECK (mfa_enabled IN (0, 1));"
        )
    if added_approval:
        conn.execute(
            "UPDATE users SET approval_status = 'suspended' WHERE is_active = 0;"
        )

    coach_cols = {
        r["name"] for r in conn.execute("PRAGMA table_info(ai_coach_messages);").fetchall()
    }
    if coach_cols:
        if "conversation_id" not in coach_cols:
            conn.execute(
                "ALTER TABLE ai_coach_messages ADD COLUMN conversation_id TEXT NOT NULL "
                "DEFAULT 'default';"
            )
        if "conversation_title" not in coach_cols:
            conn.execute(
                "ALTER TABLE ai_coach_messages ADD COLUMN conversation_title TEXT NOT NULL "
                "DEFAULT 'Career Coaching Session';"
            )
        if "updated_at" not in coach_cols:
            conn.execute(
                "ALTER TABLE ai_coach_messages ADD COLUMN updated_at TEXT NOT NULL DEFAULT '';"
            )
        if "visual_payload_json" not in coach_cols:
            conn.execute(
                "ALTER TABLE ai_coach_messages ADD COLUMN visual_payload_json TEXT NOT NULL DEFAULT '{}';"
            )
        conn.execute(
            "UPDATE ai_coach_messages SET updated_at = created_at "
            "WHERE updated_at IS NULL OR updated_at = '';"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_coach_user_conv "
            "ON ai_coach_messages(user_id, conversation_id, id ASC);"
        )

    occ_cols = {r["name"] for r in conn.execute("PRAGMA table_info(occupations);").fetchall()}
    if occ_cols:
        if "career_domain" not in occ_cols:
            conn.execute(
                "ALTER TABLE occupations ADD COLUMN career_domain TEXT NOT NULL DEFAULT '';"
            )
        if "role_origin" not in occ_cols:
            conn.execute(
                "ALTER TABLE occupations ADD COLUMN role_origin TEXT NOT NULL "
                "DEFAULT 'official_occupation';"
            )
        if "profile_metadata_json" not in occ_cols:
            conn.execute(
                "ALTER TABLE occupations ADD COLUMN profile_metadata_json TEXT NOT NULL "
                "DEFAULT '{}';"
            )

    vac_cols = {r["name"] for r in conn.execute("PRAGMA table_info(job_vacancies);").fetchall()}
    if vac_cols:
        vac_additions = (
            ("apply_url", "TEXT NOT NULL DEFAULT ''"),
            ("work_mode", "TEXT NOT NULL DEFAULT 'unspecified'"),
            ("employment_type", "TEXT NOT NULL DEFAULT 'unspecified'"),
            ("experience_tier", "TEXT NOT NULL DEFAULT 'unspecified'"),
            ("experience_min_years", "REAL NULL"),
            ("experience_max_years", "REAL NULL"),
            ("education_req", "TEXT NULL"),
            ("required_skills_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("preferred_skills_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("valid_through", "TEXT NULL"),
            ("last_verified_at", "TEXT NULL"),
            ("availability_status", "TEXT NOT NULL DEFAULT 'active'"),
            ("city_aliases_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("company_domain", "TEXT NULL"),
            ("compensation_status", "TEXT NOT NULL DEFAULT 'not_disclosed'"),
            ("compensation_type", "TEXT NOT NULL DEFAULT 'unknown'"),
            ("compensation_raw_text", "TEXT NOT NULL DEFAULT ''"),
            ("compensation_source", "TEXT NOT NULL DEFAULT ''"),
            ("stipend_monthly_inr", "REAL NULL"),
            ("eligible_degrees_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("eligible_branches_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("eligible_grad_years_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("current_academic_year", "TEXT NULL"),
            ("min_cgpa", "REAL NULL"),
            ("university_nomination_required", "INTEGER NULL"),
            ("duration_text", "TEXT NULL"),
            ("start_date_text", "TEXT NULL"),
            ("application_deadline", "TEXT NULL"),
            ("safety_status", "TEXT NOT NULL DEFAULT 'no_fee_unverified_portal'"),
            ("safety_flags_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("fee_status", "TEXT NOT NULL DEFAULT 'unknown'"),
        )
        for col_name, col_def in vac_additions:
            if col_name not in vac_cols:
                conn.execute(f"ALTER TABLE job_vacancies ADD COLUMN {col_name} {col_def};")

    profile_cols = {
        r["name"] for r in conn.execute("PRAGMA table_info(user_career_profiles);").fetchall()
    }
    if profile_cols:
        if "onboarding_completed" not in profile_cols:
            conn.execute(
                "ALTER TABLE user_career_profiles "
                "ADD COLUMN onboarding_completed INTEGER NOT NULL DEFAULT 0 "
                "CHECK (onboarding_completed IN (0, 1));"
            )
        if "onboarding_user_type" not in profile_cols:
            conn.execute(
                "ALTER TABLE user_career_profiles "
                "ADD COLUMN onboarding_user_type TEXT NULL;"
            )

    reset_cols = {
        r["name"] for r in conn.execute("PRAGMA table_info(password_reset_tokens);").fetchall()
    }
    if reset_cols:
        reset_additions = (
            (
                "channel",
                "TEXT NOT NULL DEFAULT 'admin_token' CHECK (channel IN ('admin_token', 'email_otp'))",
            ),
            ("target_email_hash", "TEXT NULL"),
            ("attempt_count", "INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0)"),
            ("max_attempts", "INTEGER NOT NULL DEFAULT 5 CHECK (max_attempts > 0)"),
            ("verified_at", "TEXT NULL"),
            ("reset_proof_hash", "TEXT NULL"),
        )
        for col_name, col_def in reset_additions:
            if col_name not in reset_cols:
                conn.execute(f"ALTER TABLE password_reset_tokens ADD COLUMN {col_name} {col_def};")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_pw_reset_email_active "
            "ON password_reset_tokens(target_email_hash, channel, used_at, created_at DESC);"
        )

    res_cols = {r["name"] for r in conn.execute("PRAGMA table_info(resumes);").fetchall()}
    if res_cols:
        if "storage_bucket" not in res_cols:
            conn.execute("ALTER TABLE resumes ADD COLUMN storage_bucket TEXT NULL;")
        if "storage_object_key" not in res_cols:
            conn.execute("ALTER TABLE resumes ADD COLUMN storage_object_key TEXT NULL;")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_pw_reset_user_active "
            "ON password_reset_tokens(user_id, channel, used_at, created_at DESC);"
        )

    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_auth_events_type_ident_time "
        "ON auth_events(event_type, identifier_masked, created_at DESC);"
    )


def _seed_default_system_settings(conn: DbConnection) -> None:
    """Idempotently seed configurable admin settings without overwriting changes."""
    from careerlens.constants import (
        DEFAULT_ACTIVE_USER_WINDOW_DAYS,
        DEFAULT_SESSION_TIMEOUT_MINUTES,
    )
    from careerlens.security.audit import utc_now_iso

    now_iso = utc_now_iso()
    defaults = (
        ("require_manual_user_approval", "0"),
        ("session_timeout_minutes", str(DEFAULT_SESSION_TIMEOUT_MINUTES)),
        ("active_user_window_days", str(DEFAULT_ACTIVE_USER_WINDOW_DAYS)),
        ("password_recovery_enabled", "1"),
    )
    conn.executemany(
        """
        INSERT INTO system_settings (setting_key, setting_value, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(setting_key) DO NOTHING;
        """,
        [(k, v, now_iso) for k, v in defaults],
    )


def _seed_default_learning_resources(conn: DbConnection) -> None:
    """Seed verified official doc references into learning_resources idempotently."""
    from careerlens.nlp.roadmap import _OFFICIAL_DOC_LINKS
    from careerlens.security.audit import utc_now_iso

    now_iso = utc_now_iso()
    conn.executemany(
        """
        INSERT INTO learning_resources (
            skill_keyword, resource_label, resource_url, resource_type, updated_at
        ) VALUES (?, ?, ?, 'official_docs', ?)
        ON CONFLICT(skill_keyword) DO NOTHING;
        """,
        [(kw, label, url, now_iso) for kw, (label, url) in _OFFICIAL_DOC_LINKS],
    )


def _seed_all_defaults(conn: DbConnection) -> None:
    seed_it_categories(conn)
    _seed_default_system_settings(conn)
    _seed_default_learning_resources(conn)


def init_database(target: DbTarget) -> None:
    """Create all schema tables/indexes and seed categories/settings idempotently."""
    if is_postgres_target(target):
        from careerlens.db.pg_schema import init_pg_database

        init_pg_database(
            target,  # type: ignore[arg-type]
            expected_tables=EXPECTED_TABLES,
            seed_fn=_seed_all_defaults,
        )
        clear_table_columns_cache()
        return

    with transaction(target) as conn:
        for stmt in _SCHEMA_STATEMENTS:
            conn.execute(stmt)
        assert isinstance(conn, sqlite3.Connection)
        _upgrade_additive_columns(conn)
        _upgrade_provider_check_constraints(conn)
        _seed_all_defaults(conn)
    clear_table_columns_cache()
