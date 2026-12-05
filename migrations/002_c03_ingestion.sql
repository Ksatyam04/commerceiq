-- C03 stores original encoding and grants tenant-bound ingestion and job access.
BEGIN;

ALTER TABLE commerce_uploads ADD COLUMN encoding text NOT NULL DEFAULT 'utf-8-sig'
    CHECK (encoding IN ('utf-8','utf-8-sig','cp1252'));

GRANT SELECT, INSERT ON stored_files, commerce_uploads, commerce_mappings,
    commerce_version_sources, job_runs, job_attempts, tenant_events TO :"runtime_role";
GRANT INSERT ON commerce_versions, commerce_quality_findings TO :"runtime_role";
GRANT USAGE ON SEQUENCE tenant_events_id_seq TO :"runtime_role";
GRANT UPDATE (status, profile, profile_job_id) ON commerce_uploads TO :"runtime_role";
GRANT UPDATE (status, progress, progress_detail, attempt_count, available_at, lease_token,
    lease_expires_at, cancel_requested_at, result, error_code, updated_at) ON job_runs TO :"runtime_role";
GRANT UPDATE (finished_at, outcome, error_code) ON job_attempts TO :"runtime_role";
GRANT UPDATE (state, manifest, manifest_sha256, artifact_key, source_rows, accepted_rows,
    excluded_rows, unparseable_rows, reconciliation_difference) ON commerce_versions TO :"runtime_role";

-- A built review candidate already points to a finalized artifact. C04 can later
-- promote it by setting state and ready_at through its separate review transition.
CREATE FUNCTION commerce_guard_review_artifact() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.state = 'review' THEN
        IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'Built version is immutable';
        END IF;
        IF NEW.state NOT IN ('review', 'ready')
           OR (to_jsonb(NEW) - 'state' - 'ready_at') IS DISTINCT FROM
              (to_jsonb(OLD) - 'state' - 'ready_at') THEN
            RAISE EXCEPTION 'Built version is immutable';
        END IF;
    END IF;
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END;
$$;

CREATE TRIGGER commerce_review_artifact_immutable BEFORE UPDATE OR DELETE ON commerce_versions
FOR EACH ROW EXECUTE FUNCTION commerce_guard_review_artifact();

COMMIT;
