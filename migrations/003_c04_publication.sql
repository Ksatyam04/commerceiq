-- Extend the restricted runtime role for reviewed, revisioned publication.
BEGIN;

GRANT INSERT ON commerce_quality_reviews TO :"runtime_role";
GRANT SELECT, INSERT ON commerce_publications TO :"runtime_role";
GRANT UPDATE (ready_at) ON commerce_versions TO :"runtime_role";
GRANT UPDATE (current_version_id) ON commerce_datasets TO :"runtime_role";

CREATE OR REPLACE FUNCTION commerce_review_warning_only() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE version_state text;
BEGIN
    SELECT state INTO version_state FROM commerce_versions
    WHERE (tenant_id, id) = (NEW.tenant_id, NEW.version_id) FOR UPDATE;
    IF version_state IS DISTINCT FROM 'review' OR NOT EXISTS (
        SELECT 1 FROM commerce_quality_findings q
        WHERE (q.tenant_id, q.version_id, q.id) = (NEW.tenant_id, NEW.version_id, NEW.finding_id)
          AND q.severity = 'warning' AND q.affected_rows > 0
    ) THEN
        RAISE EXCEPTION 'only active warnings on review candidates may be acknowledged' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE FUNCTION commerce_guard_ready_review() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        RAISE EXCEPTION 'ready version requires an existing reviewed candidate' USING ERRCODE = '23514';
    END IF;
    IF OLD.state IS DISTINCT FROM 'review' OR EXISTS (
        SELECT 1 FROM commerce_quality_findings q
        WHERE q.tenant_id = NEW.tenant_id AND q.version_id = NEW.id AND q.affected_rows > 0
          AND (q.severity = 'error' OR (q.severity = 'warning' AND NOT EXISTS (
            SELECT 1 FROM commerce_quality_reviews r
            WHERE (r.tenant_id, r.version_id, r.finding_id) = (q.tenant_id, q.version_id, q.id)
          )))
    ) THEN
        RAISE EXCEPTION 'ready version requires completed quality review' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER commerce_ready_quality_gate BEFORE UPDATE OF state ON commerce_versions
FOR EACH ROW WHEN (NEW.state = 'ready' AND OLD.state <> 'ready')
EXECUTE FUNCTION commerce_guard_ready_review();

CREATE TRIGGER commerce_ready_insert_gate BEFORE INSERT ON commerce_versions
FOR EACH ROW WHEN (NEW.state = 'ready')
EXECUTE FUNCTION commerce_guard_ready_review();

CREATE FUNCTION commerce_guard_publication_revision() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.revision::bigint <> OLD.revision::bigint + 1 OR NOT EXISTS (
        SELECT 1 FROM commerce_publications p
        WHERE (p.tenant_id, p.dataset_id, p.version_id, p.revision) =
              (NEW.tenant_id, NEW.id, NEW.current_version_id, NEW.revision)
    ) THEN
        RAISE EXCEPTION 'publication pointer requires matching history and next revision' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER commerce_pointer_history BEFORE UPDATE OF current_version_id ON commerce_datasets
FOR EACH ROW WHEN (NEW.current_version_id IS DISTINCT FROM OLD.current_version_id)
EXECUTE FUNCTION commerce_guard_publication_revision();

COMMIT;
