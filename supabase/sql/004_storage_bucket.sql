-- CareerLens AI Private Supabase Storage Bucket Setup
-- Private bucket only: 5 MiB size limit, PDF and TXT MIME types only.
-- PostgREST anon/authenticated roles receive zero access to careerlens-resumes
-- via a RESTRICTIVE policy (without granting or altering access to unrelated buckets);
-- runtime application storage calls execute server-side using service_role over REST v1.

INSERT INTO storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
VALUES (
    'careerlens-resumes',
    'careerlens-resumes',
    FALSE,
    5242880,
    ARRAY['application/pdf', 'text/plain']
)
ON CONFLICT (id) DO UPDATE SET
    public = FALSE,
    file_size_limit = EXCLUDED.file_size_limit,
    allowed_mime_types = EXCLUDED.allowed_mime_types;

-- Restrictive policy blocks anon/authenticated on careerlens-resumes even if permissive
-- policies exist elsewhere, while remaining neutral (TRUE) for unrelated buckets.
DROP POLICY IF EXISTS careerlens_resumes_deny_client_roles ON storage.objects;
CREATE POLICY careerlens_resumes_deny_client_roles ON storage.objects
    AS RESTRICTIVE
    FOR ALL TO anon, authenticated
    USING (bucket_id IS DISTINCT FROM 'careerlens-resumes')
    WITH CHECK (bucket_id IS DISTINCT FROM 'careerlens-resumes');
