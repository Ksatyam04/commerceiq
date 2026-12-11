-- Private forecast metadata and append-only historical inspection ranges.
BEGIN;

GRANT SELECT ON commerce_experiments, commerce_holdouts, commerce_evaluation_exposures TO :"runtime_role";
GRANT INSERT (id, tenant_id, dataset_id, version_id, job_id, kind, evaluation_scope, holdout_id,
    config, code_revision, created_by) ON commerce_experiments TO :"runtime_role";
GRANT UPDATE (state, result, artifact_key) ON commerce_experiments TO :"runtime_role";
GRANT INSERT ON commerce_holdouts, commerce_evaluation_exposures TO :"runtime_role";
GRANT UPDATE (state, consumed_at) ON commerce_holdouts TO :"runtime_role";

CREATE FUNCTION commerce_forecast_run_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.kind = 'forecast' AND (TG_OP = 'DELETE' OR OLD.state IN ('ready','ineligible')
        OR (OLD.state IN ('failed','cancelled') AND NOT (
            NEW.state = 'queued' AND OLD.evaluation_scope = 'final'
            AND NEW.artifact_key IS NULL AND NEW.result IS NULL))) THEN
        RAISE EXCEPTION 'completed forecast is immutable' USING ERRCODE = '23514';
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    IF OLD.kind = 'forecast' AND (to_jsonb(OLD) - ARRAY['state','result','artifact_key']) IS DISTINCT FROM
                                  (to_jsonb(NEW) - ARRAY['state','result','artifact_key']) THEN
        RAISE EXCEPTION 'forecast inputs are immutable' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER commerce_forecast_run_immutable BEFORE UPDATE OR DELETE ON commerce_experiments
    FOR EACH ROW EXECUTE FUNCTION commerce_forecast_run_guard();

CREATE TABLE commerce_forecast_inspections (
    tenant_id uuid NOT NULL,
    version_id uuid NOT NULL,
    recorded_by uuid NOT NULL,
    first_day date NOT NULL,
    last_day date NOT NULL CHECK (last_day >= first_day),
    access_path text NOT NULL CHECK (access_path IN ('analytics', 'rows')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id, version_id, recorded_by, first_day, last_day, access_path),
    FOREIGN KEY (tenant_id, version_id) REFERENCES commerce_versions(tenant_id,id),
    FOREIGN KEY (tenant_id, recorded_by) REFERENCES memberships(tenant_id,user_id)
);
CREATE INDEX commerce_forecast_inspection_days ON commerce_forecast_inspections (tenant_id, first_day, last_day);
ALTER TABLE commerce_forecast_inspections ENABLE ROW LEVEL SECURITY;
ALTER TABLE commerce_forecast_inspections FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON commerce_forecast_inspections
    USING (tenant_id = NULLIF(current_setting('app.tenant_id',true),'')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id',true),'')::uuid);
CREATE TRIGGER commerce_forecast_inspection_immutable BEFORE UPDATE OR DELETE ON commerce_forecast_inspections
    FOR EACH ROW EXECUTE FUNCTION commerce_reject_mutation();
GRANT SELECT, INSERT ON commerce_forecast_inspections TO :"runtime_role";

COMMIT;
