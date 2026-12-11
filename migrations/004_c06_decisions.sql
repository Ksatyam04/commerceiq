-- Enable decision records without granting access to experiment outputs.
BEGIN;

GRANT SELECT (tenant_id, id, dataset_id, version_id, kind, state, config)
    ON commerce_experiments TO :"runtime_role";
GRANT SELECT ON commerce_scenarios, commerce_tasks TO :"runtime_role";
GRANT INSERT (tenant_id, dataset_id, version_id, experiment_id, title, observations,
              assumptions, adjustment_pct, limitations, created_by)
    ON commerce_scenarios TO :"runtime_role";
GRANT UPDATE (title, observations, assumptions, adjustment_pct, limitations, status, revision, updated_at)
    ON commerce_scenarios TO :"runtime_role";
GRANT INSERT (tenant_id, scenario_id, title, assignee_id, due_date, created_by)
    ON commerce_tasks TO :"runtime_role";
GRANT UPDATE (title, assignee_id, due_date, status, outcome, revision, updated_at)
    ON commerce_tasks TO :"runtime_role";

CREATE INDEX commerce_tasks_scenario ON commerce_tasks (tenant_id, scenario_id, id);

CREATE FUNCTION commerce_require_active_assignee() RETURNS trigger
LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
BEGIN
    IF NEW.assignee_id IS NOT NULL THEN
        -- Serialize assignment with changes to the membership's active flag.
        PERFORM 1 FROM memberships
        WHERE tenant_id = NEW.tenant_id AND user_id = NEW.assignee_id AND active FOR SHARE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'assignee must be an active tenant member'
                USING ERRCODE = '23514', CONSTRAINT = 'commerce_task_active_assignee';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER commerce_task_active_assignee
    BEFORE INSERT OR UPDATE OF assignee_id, tenant_id ON commerce_tasks
    FOR EACH ROW EXECUTE FUNCTION commerce_require_active_assignee();

ALTER TABLE commerce_tasks ADD CONSTRAINT commerce_task_done_outcome
    CHECK (status <> 'done' OR (outcome IS NOT NULL AND
           length(regexp_replace(outcome, '[[:space:]]', '', 'g')) >= 5));

COMMIT;
