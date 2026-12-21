-- CareerLens AI Pre-Login & OTP SECURITY DEFINER Helpers
-- All functions set `search_path = pg_catalog, public` and grant EXECUTE only to careerlens_app_user.

CREATE OR REPLACE FUNCTION public.fn_auth_system_status()
RETURNS TABLE (
    user_count BIGINT,
    require_manual_user_approval BOOLEAN,
    session_timeout_minutes INTEGER,
    password_recovery_enabled BOOLEAN
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_count BIGINT;
    v_manual TEXT;
    v_timeout TEXT;
    v_recovery TEXT;
BEGIN
    SELECT COUNT(*) INTO v_count FROM public.users;
    SELECT setting_value INTO v_manual FROM public.system_settings WHERE setting_key = 'require_manual_user_approval';
    SELECT setting_value INTO v_timeout FROM public.system_settings WHERE setting_key = 'session_timeout_minutes';
    SELECT setting_value INTO v_recovery FROM public.system_settings WHERE setting_key = 'password_recovery_enabled';

    RETURN QUERY SELECT
        v_count,
        COALESCE(v_manual = '1', FALSE),
        COALESCE(NULLIF(v_timeout, '')::INTEGER, 60),
        COALESCE(v_recovery <> '0', TRUE);
END;
$$;

CREATE OR REPLACE FUNCTION public.fn_auth_lookup_login(p_identifier TEXT)
RETURNS TABLE (
    id BIGINT,
    username TEXT,
    email TEXT,
    full_name TEXT,
    password_hash TEXT,
    role TEXT,
    is_active BOOLEAN,
    approval_status TEXT,
    mfa_enabled BOOLEAN,
    mfa_secret TEXT,
    failed_login_attempts INTEGER,
    locked_until TIMESTAMPTZ,
    created_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ,
    last_login_at TIMESTAMPTZ
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_trimmed TEXT := BTRIM(COALESCE(p_identifier, ''), E' \t\r\n\v\f');
    v_ident TEXT;
BEGIN
    IF v_trimmed = '' THEN
        RETURN;
    END IF;
    IF LEFT(v_trimmed, 1) = '@' AND POSITION('@' IN SUBSTRING(v_trimmed FROM 2)) = 0 THEN
        v_ident := LOWER(BTRIM(SUBSTRING(v_trimmed FROM 2), E' \t\r\n\v\f'));
    ELSE
        v_ident := LOWER(v_trimmed);
    END IF;
    IF v_ident = '' THEN
        RETURN;
    END IF;
    RETURN QUERY
    SELECT
        u.id, u.username, u.email, u.full_name, u.password_hash, u.role, u.is_active,
        u.approval_status, u.mfa_enabled, u.mfa_secret, u.failed_login_attempts,
        u.locked_until, u.created_at, u.updated_at, u.last_login_at
    FROM public.users u
    WHERE LOWER(u.username) = v_ident OR LOWER(u.email) = v_ident
    LIMIT 1;
END;
$$;

CREATE OR REPLACE FUNCTION public.fn_auth_record_login_result(
    p_user_id BIGINT,
    p_identifier_masked TEXT,
    p_portal TEXT,
    p_success BOOLEAN,
    p_max_attempts INTEGER,
    p_lock_minutes INTEGER,
    p_event_type TEXT,
    p_status TEXT,
    p_reason TEXT,
    p_actor_username TEXT DEFAULT NULL
)
RETURNS TIMESTAMPTZ
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_now TIMESTAMPTZ := NOW();
    v_locked_until TIMESTAMPTZ := NULL;
    v_attempts INTEGER;
BEGIN
    IF p_user_id IS NOT NULL THEN
        IF p_success THEN
            UPDATE public.users
            SET failed_login_attempts = 0,
                locked_until = NULL,
                last_login_at = v_now,
                updated_at = v_now
            WHERE id = p_user_id;
        ELSIF p_event_type = 'login_failed' THEN
            SELECT failed_login_attempts INTO v_attempts
            FROM public.users WHERE id = p_user_id FOR UPDATE;
            IF FOUND THEN
                v_attempts := COALESCE(v_attempts, 0) + 1;
                IF v_attempts >= p_max_attempts THEN
                    v_locked_until := v_now + make_interval(mins => p_lock_minutes);
                END IF;
                UPDATE public.users
                SET failed_login_attempts = v_attempts,
                    locked_until = v_locked_until,
                    updated_at = v_now
                WHERE id = p_user_id;
            END IF;
        END IF;
    END IF;

    INSERT INTO public.auth_events (
        user_id, identifier_masked, portal, event_type, status, reason, created_at
    ) VALUES (
        p_user_id, COALESCE(p_identifier_masked, ''), COALESCE(p_portal, 'user'),
        p_event_type, p_status, COALESCE(p_reason, ''), v_now
    );

    IF p_actor_username IS NOT NULL AND (p_success OR v_locked_until IS NOT NULL) THEN
        INSERT INTO public.audit_logs (
            user_id, actor_username, action, resource_type, resource_id, status, details_json, created_at
        ) VALUES (
            p_user_id,
            p_actor_username,
            CASE WHEN v_locked_until IS NOT NULL THEN 'login_lockout' ELSE 'login' END,
            'session',
            COALESCE(p_user_id::TEXT, ''),
            CASE WHEN v_locked_until IS NOT NULL THEN 'denied' ELSE 'success' END,
            CASE WHEN v_locked_until IS NOT NULL
                THEN json_build_object('portal', p_portal, 'attempts', v_attempts)::TEXT
                ELSE json_build_object('portal', p_portal)::TEXT
            END,
            v_now
        );
    END IF;

    RETURN v_locked_until;
END;
$$;

CREATE OR REPLACE FUNCTION public.fn_auth_register_user(
    p_username TEXT,
    p_email TEXT,
    p_full_name TEXT,
    p_password_hash TEXT,
    p_role TEXT,
    p_allow_admin_creation BOOLEAN,
    p_explicit_manual_approval BOOLEAN DEFAULT NULL
)
RETURNS TABLE (
    id BIGINT,
    username TEXT,
    email TEXT,
    full_name TEXT,
    role TEXT,
    is_active BOOLEAN,
    approval_status TEXT,
    mfa_enabled BOOLEAN,
    created_at TIMESTAMPTZ,
    last_login_at TIMESTAMPTZ
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_now TIMESTAMPTZ := NOW();
    v_manual TEXT;
    v_use_manual BOOLEAN := FALSE;
    v_approval TEXT := 'approved';
    v_uid BIGINT;
BEGIN
    IF p_role = 'admin' AND NOT COALESCE(p_allow_admin_creation, FALSE) THEN
        RAISE EXCEPTION 'Unauthorized privilege escalation.' USING ERRCODE = '42501';
    END IF;

    IF p_role = 'user' THEN
        IF p_explicit_manual_approval IS NOT NULL THEN
            v_use_manual := p_explicit_manual_approval;
        ELSE
            SELECT setting_value INTO v_manual
            FROM public.system_settings
            WHERE setting_key = 'require_manual_user_approval';
            v_use_manual := COALESCE(v_manual = '1', FALSE);
        END IF;
        IF v_use_manual THEN
            v_approval := 'pending';
        END IF;
    END IF;

    INSERT INTO public.users (
        username, email, full_name, password_hash, role, is_active,
        approval_status, approved_at, created_at, updated_at
    ) VALUES (
        p_username, p_email, p_full_name, p_password_hash, p_role, TRUE,
        v_approval, CASE WHEN v_approval = 'approved' THEN v_now ELSE NULL END, v_now, v_now
    )
    RETURNING public.users.id INTO v_uid;

    INSERT INTO public.user_privacy_preferences (user_id, updated_at)
    VALUES (v_uid, v_now);

    IF v_approval = 'pending' THEN
        INSERT INTO public.admin_notifications (
            notif_key, title, message, severity, target_user_id, is_read, created_at
        ) VALUES (
            'pending_user_' || v_uid::TEXT,
            'New account awaiting approval: @' || p_username,
            p_full_name || ' (' || CASE
                WHEN POSITION('@' IN p_email) > 1 THEN
                    CASE
                        WHEN LENGTH(SPLIT_PART(p_email, '@', 1)) <= 1 THEN '*'
                        ELSE LEFT(SPLIT_PART(p_email, '@', 1), 1)
                             || '***'
                             || RIGHT(SPLIT_PART(p_email, '@', 1), 1)
                    END || '@' || SPLIT_PART(p_email, '@', 2)
                ELSE '[invalid-email]'
            END || ') registered and awaits administrator approval.',
            'warning',
            v_uid,
            FALSE,
            v_now
        )
        ON CONFLICT (notif_key) DO UPDATE SET
            title = EXCLUDED.title,
            message = EXCLUDED.message,
            severity = EXCLUDED.severity,
            target_user_id = EXCLUDED.target_user_id,
            is_read = FALSE,
            created_at = EXCLUDED.created_at;
    END IF;

    INSERT INTO public.auth_events (
        user_id, identifier_masked, portal, event_type, status, reason, created_at
    ) VALUES (
        v_uid, p_username, CASE WHEN p_role = 'admin' THEN 'admin' ELSE 'user' END,
        'register', 'success', v_approval, v_now
    );

    INSERT INTO public.audit_logs (
        user_id, actor_username, action, resource_type, resource_id, status, details_json, created_at
    ) VALUES (
        v_uid, p_username, 'register', 'user', v_uid::TEXT, 'success',
        json_build_object('role', p_role, 'approval_status', v_approval)::TEXT, v_now
    );

    RETURN QUERY
    SELECT u.id, u.username, u.email, u.full_name, u.role, u.is_active,
           u.approval_status, u.mfa_enabled, u.created_at, u.last_login_at
    FROM public.users u WHERE u.id = v_uid;
END;
$$;

-- OTP Step 1: Advisory-locked issuance with per-email cooldown, per-email cap, global cap,
-- and active+approved gating without exposing account existence.
CREATE OR REPLACE FUNCTION public.fn_auth_issue_reset_otp(
    p_normalized_email TEXT,
    p_target_email_hash TEXT,
    p_token_hash TEXT,
    p_ttl_minutes INTEGER,
    p_cooldown_seconds INTEGER,
    p_per_email_hourly_limit INTEGER,
    p_global_hourly_limit INTEGER
)
RETURNS TABLE (
    challenge_id BIGINT,
    should_send BOOLEAN,
    user_id BIGINT,
    expires_at TIMESTAMPTZ
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_now TIMESTAMPTZ := NOW();
    v_expires TIMESTAMPTZ := v_now + make_interval(mins => p_ttl_minutes);
    v_global_count BIGINT;
    v_email_hourly_count BIGINT;
    v_last_req TIMESTAMPTZ;
    v_user_id BIGINT;
    v_is_active BOOLEAN;
    v_approval TEXT;
    v_new_id BIGINT;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtext('pw_reset_global'));
    PERFORM pg_advisory_xact_lock(hashtext('pw_reset_otp:' || p_target_email_hash));

    SELECT COUNT(*), MAX(created_at) INTO v_email_hourly_count, v_last_req
    FROM public.auth_events
    WHERE event_type IN ('password_reset_otp_requested', 'password_reset_otp_sent')
      AND identifier_masked = p_target_email_hash
      AND created_at >= (v_now - INTERVAL '1 hour');

    IF v_last_req IS NOT NULL AND v_now < (v_last_req + make_interval(secs => p_cooldown_seconds)) THEN
        INSERT INTO public.auth_events (
            user_id, identifier_masked, portal, event_type, status, reason, created_at
        ) VALUES (
            NULL, p_target_email_hash, 'user', 'password_reset_otp_suppressed', 'denied',
            'resend_cooldown', v_now
        );
        RETURN QUERY SELECT NULL::BIGINT, FALSE, NULL::BIGINT, v_expires;
        RETURN;
    END IF;

    IF v_email_hourly_count >= p_per_email_hourly_limit THEN
        INSERT INTO public.auth_events (
            user_id, identifier_masked, portal, event_type, status, reason, created_at
        ) VALUES (
            NULL, p_target_email_hash, 'user', 'password_reset_otp_suppressed', 'denied',
            'per_email_hourly_limit', v_now
        );
        RETURN QUERY SELECT NULL::BIGINT, FALSE, NULL::BIGINT, v_expires;
        RETURN;
    END IF;

    SELECT u.id, u.is_active, u.approval_status
    INTO v_user_id, v_is_active, v_approval
    FROM public.users u
    WHERE LOWER(u.email) = LOWER(TRIM(p_normalized_email))
    LIMIT 1;

    IF v_user_id IS NULL OR NOT COALESCE(v_is_active, FALSE) OR v_approval <> 'approved' THEN
        INSERT INTO public.auth_events (
            user_id, identifier_masked, portal, event_type, status, reason, created_at
        ) VALUES (
            NULL, p_target_email_hash, 'user', 'password_reset_otp_requested', 'success', '', v_now
        );
        INSERT INTO public.auth_events (
            user_id, identifier_masked, portal, event_type, status, reason, created_at
        ) VALUES (
            v_user_id, p_target_email_hash, 'user', 'password_reset_otp_suppressed', 'denied',
            CASE
                WHEN v_user_id IS NULL THEN 'unknown_email'
                WHEN NOT COALESCE(v_is_active, FALSE) THEN 'inactive_account'
                ELSE 'status_' || v_approval
            END,
            v_now
        );
        RETURN QUERY SELECT NULL::BIGINT, FALSE, NULL::BIGINT, v_expires;
        RETURN;
    END IF;

    -- Global hourly limit protects mail quota across actual issued OTPs only
    -- (unauthenticated unknown-email probes cannot exhaust real users' capacity)
    SELECT COUNT(*) INTO v_global_count
    FROM public.auth_events
    WHERE event_type = 'password_reset_otp_sent'
      AND created_at >= (v_now - INTERVAL '1 hour');

    IF v_global_count >= p_global_hourly_limit THEN
        INSERT INTO public.auth_events (
            user_id, identifier_masked, portal, event_type, status, reason, created_at
        ) VALUES (
            v_user_id, p_target_email_hash, 'user', 'password_reset_otp_suppressed', 'denied',
            'global_hourly_limit', v_now
        );
        RETURN QUERY SELECT NULL::BIGINT, FALSE, NULL::BIGINT, v_expires;
        RETURN;
    END IF;

    UPDATE public.password_reset_tokens
    SET used_at = v_now, reset_proof_hash = NULL
    WHERE user_id = v_user_id AND channel = 'email_otp' AND used_at IS NULL;

    INSERT INTO public.password_reset_tokens (
        user_id, token_hash, issued_by_user_id, channel, target_email_hash,
        attempt_count, max_attempts, expires_at, created_at
    ) VALUES (
        v_user_id, p_token_hash, NULL, 'email_otp', p_target_email_hash,
        0, 5, v_expires, v_now
    )
    RETURNING public.password_reset_tokens.id INTO v_new_id;

    INSERT INTO public.auth_events (
        user_id, identifier_masked, portal, event_type, status, reason, created_at
    ) VALUES (
        v_user_id, p_target_email_hash, 'user', 'password_reset_otp_sent', 'success', '', v_now
    );

    RETURN QUERY SELECT v_new_id, TRUE, v_user_id, v_expires;
END;
$$;

CREATE OR REPLACE FUNCTION public.fn_auth_invalidate_reset_otp(
    p_challenge_id BIGINT,
    p_target_email_hash TEXT,
    p_reason TEXT
)
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_now TIMESTAMPTZ := NOW();
BEGIN
    UPDATE public.password_reset_tokens
    SET used_at = v_now, reset_proof_hash = NULL
    WHERE id = p_challenge_id AND used_at IS NULL;

    INSERT INTO public.auth_events (
        user_id, identifier_masked, portal, event_type, status, reason, created_at
    ) VALUES (
        NULL, COALESCE(p_target_email_hash, ''), 'user',
        'password_reset_otp_delivery_failed', 'failure', COALESCE(p_reason, 'delivery_failed'), v_now
    );
END;
$$;

-- Locks the active, unverified challenge row for serialized verification within caller's tx
CREATE OR REPLACE FUNCTION public.fn_auth_lock_active_otp(p_target_email_hash TEXT)
RETURNS TABLE (
    challenge_id BIGINT,
    user_id BIGINT,
    token_hash TEXT,
    attempt_count INTEGER,
    max_attempts INTEGER,
    expires_at TIMESTAMPTZ,
    used_at TIMESTAMPTZ,
    is_expired BOOLEAN
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_now TIMESTAMPTZ := NOW();
BEGIN
    RETURN QUERY
    SELECT
        t.id, t.user_id, t.token_hash, t.attempt_count, t.max_attempts,
        t.expires_at, t.used_at, (v_now > t.expires_at) AS is_expired
    FROM public.password_reset_tokens t
    WHERE t.target_email_hash = p_target_email_hash
      AND t.channel = 'email_otp'
      AND t.used_at IS NULL
      AND t.verified_at IS NULL
    ORDER BY t.id DESC
    LIMIT 1
    FOR UPDATE;
END;
$$;

CREATE OR REPLACE FUNCTION public.fn_auth_record_otp_verify_outcome(
    p_challenge_id BIGINT,
    p_target_email_hash TEXT,
    p_matched BOOLEAN,
    p_reset_proof_hash TEXT DEFAULT NULL,
    p_reason TEXT DEFAULT ''
)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_now TIMESTAMPTZ := NOW();
    v_row RECORD;
BEGIN
    IF p_challenge_id IS NULL THEN
        INSERT INTO public.auth_events (
            user_id, identifier_masked, portal, event_type, status, reason, created_at
        ) VALUES (
            NULL, COALESCE(p_target_email_hash, ''), 'user',
            'password_reset_otp_failed', 'failure',
            COALESCE(NULLIF(p_reason, ''), 'no_active_otp'), v_now
        );
        RETURN FALSE;
    END IF;

    SELECT id, user_id, attempt_count, max_attempts, expires_at, used_at, verified_at
    INTO v_row
    FROM public.password_reset_tokens
    WHERE id = p_challenge_id
    FOR UPDATE;

    IF NOT FOUND THEN
        INSERT INTO public.auth_events (
            user_id, identifier_masked, portal, event_type, status, reason, created_at
        ) VALUES (
            NULL, COALESCE(p_target_email_hash, ''), 'user',
            'password_reset_otp_failed', 'failure',
            COALESCE(NULLIF(p_reason, ''), 'no_active_otp'), v_now
        );
        RETURN FALSE;
    END IF;

    IF v_row.used_at IS NOT NULL OR v_now > v_row.expires_at OR v_row.attempt_count >= v_row.max_attempts THEN
        IF v_row.used_at IS NULL THEN
            UPDATE public.password_reset_tokens
            SET used_at = v_now, reset_proof_hash = NULL
            WHERE id = v_row.id;
        END IF;
        INSERT INTO public.auth_events (
            user_id, identifier_masked, portal, event_type, status, reason, created_at
        ) VALUES (
            v_row.user_id, COALESCE(p_target_email_hash, ''), 'user',
            'password_reset_otp_failed', 'failure',
            COALESCE(NULLIF(p_reason, ''), 'expired_or_exhausted'), v_now
        );
        RETURN FALSE;
    END IF;

    IF v_row.verified_at IS NOT NULL THEN
        INSERT INTO public.auth_events (
            user_id, identifier_masked, portal, event_type, status, reason, created_at
        ) VALUES (
            v_row.user_id, COALESCE(p_target_email_hash, ''), 'user',
            'password_reset_otp_failed', 'failure', 'already_verified', v_now
        );
        RETURN FALSE;
    END IF;

    IF p_matched THEN
        UPDATE public.password_reset_tokens
        SET verified_at = v_now,
            reset_proof_hash = p_reset_proof_hash
        WHERE id = v_row.id
          AND used_at IS NULL
          AND verified_at IS NULL
          AND attempt_count < max_attempts
          AND expires_at >= v_now;

        IF NOT FOUND THEN
            INSERT INTO public.auth_events (
                user_id, identifier_masked, portal, event_type, status, reason, created_at
            ) VALUES (
                v_row.user_id, COALESCE(p_target_email_hash, ''), 'user',
                'password_reset_otp_failed', 'failure', 'concurrent_state_conflict', v_now
            );
            RETURN FALSE;
        END IF;

        INSERT INTO public.auth_events (
            user_id, identifier_masked, portal, event_type, status, reason, created_at
        ) VALUES (
            v_row.user_id, COALESCE(p_target_email_hash, ''), 'user',
            'password_reset_otp_verified', 'success', '', v_now
        );
        RETURN TRUE;
    ELSE
        UPDATE public.password_reset_tokens
        SET attempt_count = attempt_count + 1,
            used_at = CASE WHEN attempt_count + 1 >= max_attempts THEN v_now ELSE used_at END,
            reset_proof_hash = CASE WHEN attempt_count + 1 >= max_attempts THEN NULL ELSE reset_proof_hash END
        WHERE id = v_row.id;

        INSERT INTO public.auth_events (
            user_id, identifier_masked, portal, event_type, status, reason, created_at
        ) VALUES (
            v_row.user_id, COALESCE(p_target_email_hash, ''), 'user',
            'password_reset_otp_failed', 'failure',
            CASE WHEN v_row.attempt_count + 1 >= v_row.max_attempts THEN 'max_attempts_exceeded' ELSE 'invalid_otp' END,
            v_now
        );
        RETURN FALSE;
    END IF;
END;
$$;

CREATE OR REPLACE FUNCTION public.fn_auth_complete_otp_reset(
    p_target_email_hash TEXT,
    p_reset_proof_hash TEXT,
    p_new_password_hash TEXT
)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_now TIMESTAMPTZ := NOW();
    v_tok RECORD;
    v_uname TEXT;
    v_is_active BOOLEAN;
    v_approval TEXT;
BEGIN
    SELECT t.id, t.user_id, t.expires_at, t.used_at, t.verified_at,
           t.reset_proof_hash, t.attempt_count, t.max_attempts
    INTO v_tok
    FROM public.password_reset_tokens t
    WHERE t.target_email_hash = p_target_email_hash
      AND t.channel = 'email_otp'
      AND t.used_at IS NULL
    ORDER BY t.id DESC
    LIMIT 1
    FOR UPDATE;

    IF NOT FOUND THEN
        INSERT INTO public.auth_events (
            user_id, identifier_masked, portal, event_type, status, reason, created_at
        ) VALUES (
            NULL, COALESCE(p_target_email_hash, ''), 'user',
            'password_reset_failed', 'failure', 'invalid_or_expired_proof', v_now
        );
        RETURN FALSE;
    END IF;

    IF v_tok.used_at IS NOT NULL OR v_now > v_tok.expires_at OR v_tok.attempt_count >= v_tok.max_attempts THEN
        IF v_tok.used_at IS NULL THEN
            UPDATE public.password_reset_tokens
            SET used_at = v_now, reset_proof_hash = NULL
            WHERE id = v_tok.id;
        END IF;
        INSERT INTO public.auth_events (
            user_id, identifier_masked, portal, event_type, status, reason, created_at
        ) VALUES (
            v_tok.user_id, COALESCE(p_target_email_hash, ''), 'user',
            'password_reset_failed', 'failure', 'expired_or_exhausted', v_now
        );
        RETURN FALSE;
    END IF;

    IF v_tok.verified_at IS NULL OR v_tok.reset_proof_hash IS NULL THEN
        INSERT INTO public.auth_events (
            user_id, identifier_masked, portal, event_type, status, reason, created_at
        ) VALUES (
            v_tok.user_id, COALESCE(p_target_email_hash, ''), 'user',
            'password_reset_failed', 'failure', 'unverified_challenge', v_now
        );
        RETURN FALSE;
    END IF;

    IF v_tok.reset_proof_hash IS DISTINCT FROM p_reset_proof_hash THEN
        UPDATE public.password_reset_tokens
        SET attempt_count = attempt_count + 1,
            used_at = CASE WHEN attempt_count + 1 >= max_attempts THEN v_now ELSE used_at END,
            reset_proof_hash = CASE WHEN attempt_count + 1 >= max_attempts THEN NULL ELSE reset_proof_hash END
        WHERE id = v_tok.id AND used_at IS NULL;

        INSERT INTO public.auth_events (
            user_id, identifier_masked, portal, event_type, status, reason, created_at
        ) VALUES (
            v_tok.user_id, COALESCE(p_target_email_hash, ''), 'user',
            'password_reset_failed', 'failure',
            CASE WHEN v_tok.attempt_count + 1 >= v_tok.max_attempts THEN 'proof_max_attempts_exceeded' ELSE 'invalid_proof' END,
            v_now
        );
        RETURN FALSE;
    END IF;

    SELECT username, is_active, approval_status
    INTO v_uname, v_is_active, v_approval
    FROM public.users
    WHERE id = v_tok.user_id
    FOR UPDATE;

    IF NOT FOUND OR NOT COALESCE(v_is_active, FALSE) OR v_approval <> 'approved' THEN
        UPDATE public.password_reset_tokens
        SET used_at = v_now, reset_proof_hash = NULL
        WHERE user_id = v_tok.user_id AND used_at IS NULL;
        RETURN FALSE;
    END IF;

    UPDATE public.users
    SET password_hash = p_new_password_hash,
        failed_login_attempts = 0,
        locked_until = NULL,
        updated_at = v_now
    WHERE id = v_tok.user_id;

    -- Single-use & full invalidation of all outstanding OTPs and admin reset tokens
    UPDATE public.password_reset_tokens
    SET used_at = v_now,
        reset_proof_hash = NULL
    WHERE user_id = v_tok.user_id AND used_at IS NULL;

    INSERT INTO public.auth_events (
        user_id, identifier_masked, portal, event_type, status, reason, created_at
    ) VALUES (
        v_tok.user_id, v_uname, 'user', 'password_reset_completed', 'success', 'email_otp', v_now
    );

    INSERT INTO public.audit_logs (
        user_id, actor_username, action, resource_type, resource_id, status, details_json, created_at
    ) VALUES (
        v_tok.user_id, v_uname, 'password_reset_completed', 'user', v_tok.user_id::TEXT,
        'success', '{"channel":"email_otp"}', v_now
    );

    RETURN TRUE;
END;
$$;

CREATE OR REPLACE FUNCTION public.fn_auth_issue_admin_reset_token(
    p_actor_id BIGINT,
    p_actor_username TEXT,
    p_target_user_id BIGINT,
    p_token_hash TEXT,
    p_expires_at TIMESTAMPTZ
)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_now TIMESTAMPTZ := NOW();
    v_target_uname TEXT;
BEGIN
    SELECT username INTO v_target_uname FROM public.users WHERE id = p_target_user_id;
    IF NOT FOUND THEN
        RETURN FALSE;
    END IF;

    UPDATE public.password_reset_tokens
    SET used_at = v_now, reset_proof_hash = NULL
    WHERE user_id = p_target_user_id AND used_at IS NULL;

    INSERT INTO public.password_reset_tokens (
        user_id, token_hash, issued_by_user_id, channel, expires_at, created_at
    ) VALUES (
        p_target_user_id, p_token_hash, p_actor_id, 'admin_token', p_expires_at, v_now
    );

    INSERT INTO public.audit_logs (
        user_id, actor_username, action, resource_type, resource_id, status, details_json, created_at
    ) VALUES (
        p_actor_id, p_actor_username, 'password_recovery_initiated', 'user',
        p_target_user_id::TEXT, 'success',
        json_build_object('target_username', v_target_uname, 'expires_at', p_expires_at)::TEXT,
        v_now
    );

    RETURN TRUE;
END;
$$;

CREATE OR REPLACE FUNCTION public.fn_auth_redeem_password_reset(
    p_identifier TEXT,
    p_token_hash TEXT,
    p_new_password_hash TEXT
)
RETURNS TABLE (
    ok BOOLEAN,
    reason TEXT,
    id BIGINT,
    username TEXT,
    email TEXT,
    full_name TEXT,
    role TEXT,
    is_active BOOLEAN,
    approval_status TEXT,
    mfa_enabled BOOLEAN,
    created_at TIMESTAMPTZ,
    last_login_at TIMESTAMPTZ
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_now TIMESTAMPTZ := NOW();
    v_trimmed TEXT := BTRIM(COALESCE(p_identifier, ''), E' \t\r\n\v\f');
    v_ident TEXT;
    v_user RECORD;
    v_tok RECORD;
BEGIN
    IF LEFT(v_trimmed, 1) = '@' AND POSITION('@' IN SUBSTRING(v_trimmed FROM 2)) = 0 THEN
        v_ident := LOWER(BTRIM(SUBSTRING(v_trimmed FROM 2), E' \t\r\n\v\f'));
    ELSE
        v_ident := LOWER(v_trimmed);
    END IF;
    IF v_ident = '' THEN
        RETURN QUERY SELECT FALSE, 'invalid_identifier', NULL::BIGINT, NULL::TEXT, NULL::TEXT,
            NULL::TEXT, NULL::TEXT, NULL::BOOLEAN, NULL::TEXT, NULL::BOOLEAN,
            NULL::TIMESTAMPTZ, NULL::TIMESTAMPTZ;
        RETURN;
    END IF;
    SELECT u.* INTO v_user
    FROM public.users u
    WHERE LOWER(u.username) = v_ident OR LOWER(u.email) = v_ident
    LIMIT 1
    FOR UPDATE;

    IF NOT FOUND THEN
        RETURN QUERY SELECT FALSE, 'invalid_identifier', NULL::BIGINT, NULL::TEXT, NULL::TEXT,
            NULL::TEXT, NULL::TEXT, NULL::BOOLEAN, NULL::TEXT, NULL::BOOLEAN,
            NULL::TIMESTAMPTZ, NULL::TIMESTAMPTZ;
        RETURN;
    END IF;

    SELECT t.* INTO v_tok
    FROM public.password_reset_tokens t
    WHERE t.user_id = v_user.id AND t.token_hash = p_token_hash AND t.channel = 'admin_token'
    FOR UPDATE;

    IF NOT FOUND OR v_tok.used_at IS NOT NULL THEN
        INSERT INTO public.auth_events (
            user_id, identifier_masked, portal, event_type, status, reason, created_at
        ) VALUES (
            v_user.id, v_user.username, 'user', 'password_reset_failed', 'failure', 'invalid_or_used_token', v_now
        );
        RETURN QUERY SELECT FALSE, 'invalid_or_used_token', NULL::BIGINT, NULL::TEXT, NULL::TEXT,
            NULL::TEXT, NULL::TEXT, NULL::BOOLEAN, NULL::TEXT, NULL::BOOLEAN,
            NULL::TIMESTAMPTZ, NULL::TIMESTAMPTZ;
        RETURN;
    END IF;

    IF v_now > v_tok.expires_at THEN
        INSERT INTO public.auth_events (
            user_id, identifier_masked, portal, event_type, status, reason, created_at
        ) VALUES (
            v_user.id, v_user.username, 'user', 'password_reset_failed', 'failure', 'expired_token', v_now
        );
        RETURN QUERY SELECT FALSE, 'expired_token', NULL::BIGINT, NULL::TEXT, NULL::TEXT,
            NULL::TEXT, NULL::TEXT, NULL::BOOLEAN, NULL::TEXT, NULL::BOOLEAN,
            NULL::TIMESTAMPTZ, NULL::TIMESTAMPTZ;
        RETURN;
    END IF;

    UPDATE public.users
    SET password_hash = p_new_password_hash,
        failed_login_attempts = 0,
        locked_until = NULL,
        updated_at = v_now
    WHERE id = v_user.id;

    UPDATE public.password_reset_tokens
    SET used_at = v_now, reset_proof_hash = NULL
    WHERE user_id = v_user.id AND used_at IS NULL;

    INSERT INTO public.auth_events (
        user_id, identifier_masked, portal, event_type, status, reason, created_at
    ) VALUES (
        v_user.id, v_user.username, 'user', 'password_reset_completed', 'success', '', v_now
    );

    INSERT INTO public.audit_logs (
        user_id, actor_username, action, resource_type, resource_id, status, details_json, created_at
    ) VALUES (
        v_user.id, v_user.username, 'password_reset_completed', 'user', v_user.id::TEXT, 'success', '{}', v_now
    );

    RETURN QUERY
    SELECT TRUE, 'ok', u.id, u.username, u.email, u.full_name, u.role, u.is_active,
           u.approval_status, u.mfa_enabled, u.created_at, u.last_login_at
    FROM public.users u WHERE u.id = v_user.id;
END;
$$;

-- Self-service / admin-scoped password update RPC so careerlens_app_user never needs
-- direct SQL UPDATE grant on public.users.password_hash
CREATE OR REPLACE FUNCTION public.fn_auth_change_password(
    p_user_id BIGINT,
    p_new_password_hash TEXT
)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_now TIMESTAMPTZ := NOW();
BEGIN
    IF p_user_id IS NULL OR (
        p_user_id IS DISTINCT FROM public._cl_current_user_id()
        AND NOT (public._cl_is_admin() OR public._cl_is_system())
    ) THEN
        RAISE EXCEPTION 'Unauthorized password change.' USING ERRCODE = '42501';
    END IF;

    UPDATE public.users
    SET password_hash = p_new_password_hash,
        updated_at = v_now
    WHERE id = p_user_id AND is_active = TRUE;

    RETURN FOUND;
END;
$$;

-- Restrict EXECUTE strictly to careerlens_app_user
REVOKE ALL ON FUNCTION public.fn_auth_system_status() FROM PUBLIC;
REVOKE ALL ON FUNCTION public.fn_auth_lookup_login(TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.fn_auth_record_login_result(BIGINT, TEXT, TEXT, BOOLEAN, INTEGER, INTEGER, TEXT, TEXT, TEXT, TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.fn_auth_register_user(TEXT, TEXT, TEXT, TEXT, TEXT, BOOLEAN, BOOLEAN) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.fn_auth_issue_reset_otp(TEXT, TEXT, TEXT, INTEGER, INTEGER, INTEGER, INTEGER) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.fn_auth_invalidate_reset_otp(BIGINT, TEXT, TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.fn_auth_lock_active_otp(TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.fn_auth_record_otp_verify_outcome(BIGINT, TEXT, BOOLEAN, TEXT, TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.fn_auth_complete_otp_reset(TEXT, TEXT, TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.fn_auth_issue_admin_reset_token(BIGINT, TEXT, BIGINT, TEXT, TIMESTAMPTZ) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.fn_auth_redeem_password_reset(TEXT, TEXT, TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.fn_auth_change_password(BIGINT, TEXT) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION public.fn_auth_system_status() TO careerlens_app_user;
GRANT EXECUTE ON FUNCTION public.fn_auth_lookup_login(TEXT) TO careerlens_app_user;
GRANT EXECUTE ON FUNCTION public.fn_auth_record_login_result(BIGINT, TEXT, TEXT, BOOLEAN, INTEGER, INTEGER, TEXT, TEXT, TEXT, TEXT) TO careerlens_app_user;
GRANT EXECUTE ON FUNCTION public.fn_auth_register_user(TEXT, TEXT, TEXT, TEXT, TEXT, BOOLEAN, BOOLEAN) TO careerlens_app_user;
GRANT EXECUTE ON FUNCTION public.fn_auth_issue_reset_otp(TEXT, TEXT, TEXT, INTEGER, INTEGER, INTEGER, INTEGER) TO careerlens_app_user;
GRANT EXECUTE ON FUNCTION public.fn_auth_invalidate_reset_otp(BIGINT, TEXT, TEXT) TO careerlens_app_user;
GRANT EXECUTE ON FUNCTION public.fn_auth_lock_active_otp(TEXT) TO careerlens_app_user;
GRANT EXECUTE ON FUNCTION public.fn_auth_record_otp_verify_outcome(BIGINT, TEXT, BOOLEAN, TEXT, TEXT) TO careerlens_app_user;
GRANT EXECUTE ON FUNCTION public.fn_auth_complete_otp_reset(TEXT, TEXT, TEXT) TO careerlens_app_user;
GRANT EXECUTE ON FUNCTION public.fn_auth_issue_admin_reset_token(BIGINT, TEXT, BIGINT, TEXT, TIMESTAMPTZ) TO careerlens_app_user;
GRANT EXECUTE ON FUNCTION public.fn_auth_redeem_password_reset(TEXT, TEXT, TEXT) TO careerlens_app_user;
GRANT EXECUTE ON FUNCTION public.fn_auth_change_password(BIGINT, TEXT) TO careerlens_app_user;
