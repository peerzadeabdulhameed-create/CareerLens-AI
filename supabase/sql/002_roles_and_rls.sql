-- CareerLens AI Restricted Role & Forced Row Level Security (RLS)
-- NOTE: Before running in production, create `careerlens_app_user` manually with a strong
-- password from Secrets Manager (do NOT hardcode production passwords in SQL files).
--
-- Example manual creation as schema owner / postgres:
--   CREATE ROLE careerlens_app_user WITH LOGIN PASSWORD '<STRONG_GENERATED_PASSWORD>'
--       NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'careerlens_app_user') THEN
        CREATE ROLE careerlens_app_user
            WITH NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT;
    END IF;
END $$;

-- Lock down PostgREST / public exposure completely
REVOKE ALL ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        EXECUTE 'REVOKE ALL ON SCHEMA public FROM anon';
        EXECUTE 'REVOKE ALL ON ALL TABLES IN SCHEMA public FROM anon';
        EXECUTE 'REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM anon';
        EXECUTE 'REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM anon';
        EXECUTE 'ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM anon';
        EXECUTE 'ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM anon';
        EXECUTE 'ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON FUNCTIONS FROM anon';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        EXECUTE 'REVOKE ALL ON SCHEMA public FROM authenticated';
        EXECUTE 'REVOKE ALL ON ALL TABLES IN SCHEMA public FROM authenticated';
        EXECUTE 'REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM authenticated';
        EXECUTE 'REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM authenticated';
        EXECUTE 'ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM authenticated';
        EXECUTE 'ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM authenticated';
        EXECUTE 'ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON FUNCTIONS FROM authenticated';
    END IF;
END $$;

-- Least-privilege runtime grants to careerlens_app_user (password_reset_tokens excluded!)
GRANT USAGE ON SCHEMA public TO careerlens_app_user;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO careerlens_app_user;
REVOKE ALL ON TABLE public.password_reset_tokens FROM careerlens_app_user;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO careerlens_app_user;
REVOKE ALL ON SEQUENCE public.password_reset_tokens_id_seq FROM careerlens_app_user;

-- Append-only security, audit, approval, and telemetry tables: SELECT + INSERT only
REVOKE ALL ON TABLE public.audit_logs FROM careerlens_app_user;
GRANT SELECT, INSERT ON TABLE public.audit_logs TO careerlens_app_user;
GRANT USAGE, SELECT ON SEQUENCE public.audit_logs_id_seq TO careerlens_app_user;

REVOKE ALL ON TABLE public.auth_events FROM careerlens_app_user;
GRANT SELECT, INSERT ON TABLE public.auth_events TO careerlens_app_user;
GRANT USAGE, SELECT ON SEQUENCE public.auth_events_id_seq TO careerlens_app_user;

REVOKE ALL ON TABLE public.user_approval_history FROM careerlens_app_user;
GRANT SELECT, INSERT ON TABLE public.user_approval_history TO careerlens_app_user;
GRANT USAGE, SELECT ON SEQUENCE public.user_approval_history_id_seq TO careerlens_app_user;

REVOKE ALL ON TABLE public.api_usage_log FROM careerlens_app_user;
GRANT SELECT, INSERT ON TABLE public.api_usage_log TO careerlens_app_user;
GRANT USAGE, SELECT ON SEQUENCE public.api_usage_log_id_seq TO careerlens_app_user;

-- Protect sensitive columns on public.users: password_hash, role, lockout, and identity fields
-- cannot be updated directly via SQL by careerlens_app_user (managed by SECURITY DEFINER RPCs)
REVOKE UPDATE ON TABLE public.users FROM careerlens_app_user;
GRANT UPDATE (
    full_name,
    updated_at,
    is_active,
    approval_status,
    approved_by_user_id,
    approved_at,
    approval_note,
    mfa_secret,
    mfa_enabled
) ON TABLE public.users TO careerlens_app_user;

-- Transaction-local RLS helper accessors
CREATE OR REPLACE FUNCTION public._cl_current_user_id()
RETURNS BIGINT
LANGUAGE sql
STABLE
AS $$
    SELECT NULLIF(current_setting('app.current_user_id', true), '')::BIGINT;
$$;

CREATE OR REPLACE FUNCTION public._cl_current_user_role()
RETURNS TEXT
LANGUAGE sql
STABLE
AS $$
    SELECT COALESCE(NULLIF(current_setting('app.current_user_role', true), ''), '');
$$;

CREATE OR REPLACE FUNCTION public._cl_is_admin()
RETURNS BOOLEAN
LANGUAGE sql
STABLE
AS $$
    SELECT public._cl_current_user_role() = 'admin';
$$;

CREATE OR REPLACE FUNCTION public._cl_is_system()
RETURNS BOOLEAN
LANGUAGE sql
STABLE
AS $$
    SELECT COALESCE(current_setting('app.system_scope', true), 'false') = 'true';
$$;

REVOKE ALL ON FUNCTION public._cl_current_user_id() FROM PUBLIC;
REVOKE ALL ON FUNCTION public._cl_current_user_role() FROM PUBLIC;
REVOKE ALL ON FUNCTION public._cl_is_admin() FROM PUBLIC;
REVOKE ALL ON FUNCTION public._cl_is_system() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public._cl_current_user_id() TO careerlens_app_user;
GRANT EXECUTE ON FUNCTION public._cl_current_user_role() TO careerlens_app_user;
GRANT EXECUTE ON FUNCTION public._cl_is_admin() TO careerlens_app_user;
GRANT EXECUTE ON FUNCTION public._cl_is_system() TO careerlens_app_user;

-- Force RLS on all 33 tables
DO $$
DECLARE
    tbl TEXT;
    all_tables TEXT[] := ARRAY[
        'users', 'user_privacy_preferences', 'resumes', 'resume_extractions',
        'dataset_versions', 'it_categories', 'occupations', 'skills',
        'occupation_skill_map', 'career_recommendations', 'job_vacancies',
        'job_search_cache', 'api_usage_log', 'audit_logs', 'backup_history',
        'user_career_profiles', 'learning_roadmap_items', 'skill_assessments',
        'readiness_history', 'saved_jobs', 'job_applications',
        'interview_practice_logs', 'interview_sessions', 'interview_turns',
        'coding_submissions', 'user_notifications', 'ai_coach_messages',
        'user_approval_history', 'system_settings', 'admin_notifications',
        'auth_events', 'password_reset_tokens', 'learning_resources'
    ];
BEGIN
    FOREACH tbl IN ARRAY all_tables LOOP
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', tbl);
        EXECUTE format('ALTER TABLE public.%I FORCE ROW LEVEL SECURITY', tbl);
    END LOOP;
END $$;

-- 1. public.users (pre-login access goes through SECURITY DEFINER helpers only)
DROP POLICY IF EXISTS users_select_self_or_admin ON public.users;
CREATE POLICY users_select_self_or_admin ON public.users
    FOR SELECT TO careerlens_app_user
    USING (id = public._cl_current_user_id() OR public._cl_is_admin() OR public._cl_is_system());

DROP POLICY IF EXISTS users_update_self_or_admin ON public.users;
CREATE POLICY users_update_self_or_admin ON public.users
    FOR UPDATE TO careerlens_app_user
    USING (id = public._cl_current_user_id() OR public._cl_is_admin() OR public._cl_is_system())
    WITH CHECK (id = public._cl_current_user_id() OR public._cl_is_admin() OR public._cl_is_system());

DROP POLICY IF EXISTS users_delete_self_or_admin ON public.users;
CREATE POLICY users_delete_self_or_admin ON public.users
    FOR DELETE TO careerlens_app_user
    USING (id = public._cl_current_user_id() OR public._cl_is_admin() OR public._cl_is_system());

-- Defense-in-depth trigger preventing non-admin/non-system careerlens_app_user updates
-- from modifying privileged account columns (role, approval, MFA, lockout, identity, password)
CREATE OR REPLACE FUNCTION public.fn_users_protect_privileged_columns()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF current_user = 'careerlens_app_user'
       AND NOT (public._cl_is_admin() OR public._cl_is_system()) THEN
        IF NEW.id IS DISTINCT FROM OLD.id
           OR NEW.username IS DISTINCT FROM OLD.username
           OR NEW.email IS DISTINCT FROM OLD.email
           OR NEW.password_hash IS DISTINCT FROM OLD.password_hash
           OR NEW.role IS DISTINCT FROM OLD.role
           OR NEW.is_active IS DISTINCT FROM OLD.is_active
           OR NEW.approval_status IS DISTINCT FROM OLD.approval_status
           OR NEW.approved_by_user_id IS DISTINCT FROM OLD.approved_by_user_id
           OR NEW.approved_at IS DISTINCT FROM OLD.approved_at
           OR NEW.approval_note IS DISTINCT FROM OLD.approval_note
           OR NEW.mfa_secret IS DISTINCT FROM OLD.mfa_secret
           OR NEW.mfa_enabled IS DISTINCT FROM OLD.mfa_enabled
           OR NEW.failed_login_attempts IS DISTINCT FROM OLD.failed_login_attempts
           OR NEW.locked_until IS DISTINCT FROM OLD.locked_until
           OR NEW.created_at IS DISTINCT FROM OLD.created_at
           OR NEW.last_login_at IS DISTINCT FROM OLD.last_login_at THEN
            RAISE EXCEPTION
                'Privileged user columns cannot be modified without administrator authorization.'
                USING ERRCODE = '42501';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

REVOKE ALL ON FUNCTION public.fn_users_protect_privileged_columns() FROM PUBLIC;

DROP TRIGGER IF EXISTS trg_users_protect_privileged_columns ON public.users;
CREATE TRIGGER trg_users_protect_privileged_columns
    BEFORE UPDATE ON public.users
    FOR EACH ROW
    EXECUTE FUNCTION public.fn_users_protect_privileged_columns();

-- 2. Strictly user-owned tables
DO $$
DECLARE
    tbl TEXT;
    owned_tables TEXT[] := ARRAY[
        'user_privacy_preferences', 'resumes', 'resume_extractions',
        'career_recommendations', 'user_career_profiles', 'learning_roadmap_items',
        'skill_assessments', 'readiness_history', 'saved_jobs', 'job_applications',
        'interview_practice_logs', 'interview_sessions', 'interview_turns',
        'coding_submissions', 'user_notifications', 'ai_coach_messages'
    ];
BEGIN
    FOREACH tbl IN ARRAY owned_tables LOOP
        EXECUTE format('DROP POLICY IF EXISTS %I ON public.%I', tbl || '_owner_or_admin', tbl);
        EXECUTE format(
            'CREATE POLICY %I ON public.%I FOR ALL TO careerlens_app_user '
            'USING (user_id = public._cl_current_user_id() OR public._cl_is_admin() OR public._cl_is_system()) '
            'WITH CHECK (user_id = public._cl_current_user_id() OR public._cl_is_admin() OR public._cl_is_system())',
            tbl || '_owner_or_admin',
            tbl
        );
    END LOOP;
END $$;

-- 3. Reference taxonomy & job catalog tables (read for app runtime; write for admin/system)
DO $$
DECLARE
    tbl TEXT;
    catalog_tables TEXT[] := ARRAY[
        'dataset_versions', 'it_categories', 'occupations', 'skills',
        'occupation_skill_map', 'learning_resources', 'job_vacancies', 'job_search_cache'
    ];
BEGIN
    FOREACH tbl IN ARRAY catalog_tables LOOP
        EXECUTE format('DROP POLICY IF EXISTS %I ON public.%I', tbl || '_read_all', tbl);
        EXECUTE format(
            'CREATE POLICY %I ON public.%I FOR SELECT TO careerlens_app_user USING (TRUE)',
            tbl || '_read_all',
            tbl
        );
        EXECUTE format('DROP POLICY IF EXISTS %I ON public.%I', tbl || '_write_admin_or_system', tbl);
        EXECUTE format(
            'CREATE POLICY %I ON public.%I FOR ALL TO careerlens_app_user '
            'USING (public._cl_is_admin() OR public._cl_is_system()) '
            'WITH CHECK (public._cl_is_admin() OR public._cl_is_system())',
            tbl || '_write_admin_or_system',
            tbl
        );
    END LOOP;
END $$;

-- job_vacancies & job_search_cache writes stay restricted to admin/system scope
-- (ordinary user sessions have SELECT only via *_read_all)
DROP POLICY IF EXISTS job_vacancies_runtime_upsert ON public.job_vacancies;
DROP POLICY IF EXISTS job_vacancies_runtime_update ON public.job_vacancies;
DROP POLICY IF EXISTS job_search_cache_runtime_write ON public.job_search_cache;

-- 4. system_settings (readable pre-login for UI timeout/manual-approval posture; admin-writable)
DROP POLICY IF EXISTS system_settings_read_all ON public.system_settings;
CREATE POLICY system_settings_read_all ON public.system_settings
    FOR SELECT TO careerlens_app_user
    USING (TRUE);

DROP POLICY IF EXISTS system_settings_write_admin ON public.system_settings;
CREATE POLICY system_settings_write_admin ON public.system_settings
    FOR ALL TO careerlens_app_user
    USING (public._cl_is_admin() OR public._cl_is_system())
    WITH CHECK (public._cl_is_admin() OR public._cl_is_system());

-- 5. Audit & telemetry tables
DROP POLICY IF EXISTS audit_logs_insert_scoped ON public.audit_logs;
CREATE POLICY audit_logs_insert_scoped ON public.audit_logs
    FOR INSERT TO careerlens_app_user
    WITH CHECK (
        user_id IS NULL
        OR user_id = public._cl_current_user_id()
        OR public._cl_is_admin()
        OR public._cl_is_system()
    );

DROP POLICY IF EXISTS audit_logs_select_scoped ON public.audit_logs;
CREATE POLICY audit_logs_select_scoped ON public.audit_logs
    FOR SELECT TO careerlens_app_user
    USING (
        public._cl_is_admin()
        OR public._cl_is_system()
        OR user_id = public._cl_current_user_id()
    );

DROP POLICY IF EXISTS auth_events_select_admin ON public.auth_events;
CREATE POLICY auth_events_select_admin ON public.auth_events
    FOR SELECT TO careerlens_app_user
    USING (public._cl_is_admin() OR public._cl_is_system());

DROP POLICY IF EXISTS auth_events_insert_scoped ON public.auth_events;
CREATE POLICY auth_events_insert_scoped ON public.auth_events
    FOR INSERT TO careerlens_app_user
    WITH CHECK (
        user_id = public._cl_current_user_id()
        OR (
            user_id IS NULL
            AND (
                public._cl_current_user_id() IS NULL
                OR public._cl_is_admin()
                OR public._cl_is_system()
            )
        )
        OR public._cl_is_admin()
        OR public._cl_is_system()
    );

DROP POLICY IF EXISTS api_usage_insert_auth ON public.api_usage_log;
CREATE POLICY api_usage_insert_auth ON public.api_usage_log
    FOR INSERT TO careerlens_app_user
    WITH CHECK (public._cl_current_user_id() IS NOT NULL OR public._cl_is_system());

DROP POLICY IF EXISTS api_usage_select_admin ON public.api_usage_log;
CREATE POLICY api_usage_select_admin ON public.api_usage_log
    FOR SELECT TO careerlens_app_user
    USING (public._cl_is_admin() OR public._cl_is_system());

-- 6. Admin-only governance tables
-- user_approval_history is strictly append-only (SELECT + INSERT only)
DROP POLICY IF EXISTS user_approval_history_admin_only ON public.user_approval_history;
DROP POLICY IF EXISTS user_approval_history_select_admin ON public.user_approval_history;
CREATE POLICY user_approval_history_select_admin ON public.user_approval_history
    FOR SELECT TO careerlens_app_user
    USING (public._cl_is_admin() OR public._cl_is_system());

DROP POLICY IF EXISTS user_approval_history_insert_admin ON public.user_approval_history;
CREATE POLICY user_approval_history_insert_admin ON public.user_approval_history
    FOR INSERT TO careerlens_app_user
    WITH CHECK (public._cl_is_admin() OR public._cl_is_system());

DO $$
DECLARE
    tbl TEXT;
    admin_tables TEXT[] := ARRAY['admin_notifications', 'backup_history'];
BEGIN
    FOREACH tbl IN ARRAY admin_tables LOOP
        EXECUTE format('DROP POLICY IF EXISTS %I ON public.%I', tbl || '_admin_only', tbl);
        EXECUTE format(
            'CREATE POLICY %I ON public.%I FOR ALL TO careerlens_app_user '
            'USING (public._cl_is_admin() OR public._cl_is_system()) '
            'WITH CHECK (public._cl_is_admin() OR public._cl_is_system())',
            tbl || '_admin_only',
            tbl
        );
    END LOOP;
END $$;

-- 7. password_reset_tokens: deny all direct runtime access (use SECURITY DEFINER helpers)
DROP POLICY IF EXISTS password_reset_tokens_deny_direct ON public.password_reset_tokens;
CREATE POLICY password_reset_tokens_deny_direct ON public.password_reset_tokens
    FOR ALL TO careerlens_app_user
    USING (FALSE)
    WITH CHECK (FALSE);

-- 8. schema_migrations (if provisioned): read-only for admin/system scope
DO $$
BEGIN
    IF to_regclass('public.schema_migrations') IS NOT NULL THEN
        EXECUTE 'REVOKE ALL ON TABLE public.schema_migrations FROM PUBLIC';
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
            EXECUTE 'REVOKE ALL ON TABLE public.schema_migrations FROM anon';
        END IF;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
            EXECUTE 'REVOKE ALL ON TABLE public.schema_migrations FROM authenticated';
        END IF;
        EXECUTE 'REVOKE ALL ON TABLE public.schema_migrations FROM careerlens_app_user';
        EXECUTE 'GRANT SELECT ON TABLE public.schema_migrations TO careerlens_app_user';
        EXECUTE 'ALTER TABLE public.schema_migrations ENABLE ROW LEVEL SECURITY';
        EXECUTE 'ALTER TABLE public.schema_migrations FORCE ROW LEVEL SECURITY';
        EXECUTE 'DROP POLICY IF EXISTS schema_migrations_select_admin ON public.schema_migrations';
        EXECUTE 'CREATE POLICY schema_migrations_select_admin ON public.schema_migrations '
                'FOR SELECT TO careerlens_app_user '
                'USING (public._cl_is_admin() OR public._cl_is_system())';
    END IF;
END $$;
