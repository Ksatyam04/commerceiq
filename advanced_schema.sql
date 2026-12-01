-- Required CommerceIQ post-MVP coverage extension, PostgreSQL 17.
-- Apply shared/core.sql, then projects/commerceiq/schema.sql, then this file.
-- Ridge uses commerce_experiments(kind='forecast', method='lag_regression').
-- The existing global commerce_evaluation_exposures protocol remains authoritative.
BEGIN;

CREATE TABLE commerce_segment_runs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    dataset_id uuid NOT NULL,
    version_id uuid NOT NULL,
    job_id uuid NOT NULL,
    state text NOT NULL DEFAULT 'queued'
        CHECK (state IN ('queued','running','ready','failed','cancelled')),
    clustering_status text NOT NULL DEFAULT 'pending'
        CHECK (clustering_status IN ('pending','recommended','rules_preferred','ineligible')),
    as_of_date date NOT NULL,
    lookback_days integer NOT NULL CHECK (lookback_days BETWEEN 30 AND 730),
    config jsonb NOT NULL CHECK (jsonb_typeof(config)='object'),
    config_sha256 char(64) NOT NULL CHECK (config_sha256 ~ '^[0-9a-f]{64}$'),
    source_group_manifest_sha256 char(64)
        CHECK (source_group_manifest_sha256 IS NULL OR source_group_manifest_sha256 ~ '^[0-9a-f]{64}$'),
    feature_version text NOT NULL,
    code_revision text NOT NULL,
    eligible_customers integer CHECK (eligible_customers >= 0),
    excluded_customers integer CHECK (excluded_customers >= 0),
    anonymous_rows bigint CHECK (anonymous_rows >= 0),
    fit_customers integer CHECK (fit_customers BETWEEN 0 AND 20000),
    selected_k integer CHECK (selected_k BETWEEN 2 AND 6),
    feature_artifact_id uuid,
    model_artifact_id uuid,
    report_artifact_id uuid,
    diagnostics jsonb CHECK (diagnostics IS NULL OR jsonb_typeof(diagnostics)='object'),
    created_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    UNIQUE (tenant_id,id),
    UNIQUE (tenant_id,version_id,id),
    UNIQUE (tenant_id,job_id),
    CHECK (fit_customers IS NULL OR eligible_customers IS NULL OR fit_customers <= eligible_customers),
    CHECK (state <> 'ready' OR (
        clustering_status <> 'pending' AND eligible_customers IS NOT NULL
        AND excluded_customers IS NOT NULL AND anonymous_rows IS NOT NULL
        AND fit_customers IS NOT NULL AND feature_artifact_id IS NOT NULL
        AND report_artifact_id IS NOT NULL AND diagnostics IS NOT NULL AND completed_at IS NOT NULL
        AND source_group_manifest_sha256 IS NOT NULL)),
    CHECK (clustering_status NOT IN ('recommended','rules_preferred')
        OR (selected_k IS NOT NULL AND model_artifact_id IS NOT NULL)),
    CHECK (clustering_status <> 'ineligible' OR selected_k IS NULL),
    FOREIGN KEY (tenant_id,dataset_id,version_id)
        REFERENCES commerce_versions(tenant_id,dataset_id,id),
    FOREIGN KEY (tenant_id,job_id) REFERENCES job_runs(tenant_id,id),
    FOREIGN KEY (tenant_id,feature_artifact_id) REFERENCES stored_files(tenant_id,id),
    FOREIGN KEY (tenant_id,model_artifact_id) REFERENCES stored_files(tenant_id,id),
    FOREIGN KEY (tenant_id,report_artifact_id) REFERENCES stored_files(tenant_id,id),
    FOREIGN KEY (tenant_id,created_by) REFERENCES memberships(tenant_id,user_id)
);

CREATE TABLE commerce_segment_members (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    run_id uuid NOT NULL,
    customer_key char(64) NOT NULL CHECK (customer_key ~ '^[0-9a-f]{64}$'),
    customer_ref text NOT NULL CHECK (length(customer_ref) BETWEEN 1 AND 2048),
    recency_days integer NOT NULL CHECK (recency_days BETWEEN 0 AND 730),
    frequency_orders integer NOT NULL CHECK (frequency_orders > 0),
    monetary_value numeric(38,10) NOT NULL CHECK (monetary_value > 0 AND monetary_value <> 'NaN'::numeric),
    signed_return_amount numeric(38,10) NOT NULL
        CHECK (signed_return_amount <= 0 AND signed_return_amount <> 'NaN'::numeric),
    rule_segment text NOT NULL CHECK (rule_segment IN (
        'recent_repeat_high_spend','long_since_purchase','single_observed_order','other_observed')),
    cluster_no integer CHECK (cluster_no BETWEEN 1 AND 6),
    z_recency numeric(18,8) CHECK (abs(z_recency) <= 1000),
    z_frequency numeric(18,8) CHECK (abs(z_frequency) <= 1000),
    z_monetary numeric(18,8) CHECK (abs(z_monetary) <= 1000),
    centroid_distance numeric(20,8) CHECK (centroid_distance BETWEEN 0 AND 1000000),
    outlier_reasons text[] NOT NULL DEFAULT '{}'
        CHECK (outlier_reasons <@ ARRAY['feature_tail','centroid_distance']::text[]),
    UNIQUE (tenant_id,id),
    UNIQUE (tenant_id,run_id,id),
    UNIQUE (tenant_id,run_id,customer_key),
    CHECK ((cluster_no IS NULL AND centroid_distance IS NULL)
        OR (cluster_no IS NOT NULL AND centroid_distance IS NOT NULL
            AND z_recency IS NOT NULL AND z_frequency IS NOT NULL AND z_monetary IS NOT NULL)),
    FOREIGN KEY (tenant_id,run_id) REFERENCES commerce_segment_runs(tenant_id,id)
);

CREATE TABLE commerce_segment_labels (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants(id),
    run_id uuid NOT NULL,
    segment_key text NOT NULL CHECK (segment_key ~
        '^(cluster:[1-6]|rule:(recent_repeat_high_spend|long_since_purchase|single_observed_order|other_observed))$'),
    label text NOT NULL CHECK (length(btrim(label)) BETWEEN 1 AND 120),
    rationale text NOT NULL CHECK (length(btrim(rationale)) BETWEEN 10 AND 2000),
    revision integer NOT NULL DEFAULT 0 CHECK (revision >= 0),
    updated_by uuid NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id,id),
    UNIQUE (tenant_id,run_id,segment_key),
    FOREIGN KEY (tenant_id,run_id) REFERENCES commerce_segment_runs(tenant_id,id),
    FOREIGN KEY (tenant_id,updated_by) REFERENCES memberships(tenant_id,user_id)
);

-- Existing scenarios/tasks remain the action workflow; no parallel task subsystem.
ALTER TABLE commerce_scenarios ADD COLUMN segment_run_id uuid;
ALTER TABLE commerce_scenarios ADD COLUMN segment_key text;
ALTER TABLE commerce_scenarios ADD COLUMN segment_initial_task_id uuid;
ALTER TABLE commerce_tasks ADD CONSTRAINT commerce_task_scenario_id_unique
    UNIQUE (tenant_id,scenario_id,id);
ALTER TABLE commerce_scenarios ADD CONSTRAINT commerce_scenario_segment_fk
    FOREIGN KEY (tenant_id,version_id,segment_run_id)
    REFERENCES commerce_segment_runs(tenant_id,version_id,id);
ALTER TABLE commerce_scenarios ADD CONSTRAINT commerce_segment_initial_task_fk
    FOREIGN KEY (tenant_id,id,segment_initial_task_id)
    REFERENCES commerce_tasks(tenant_id,scenario_id,id) DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE commerce_scenarios ADD CONSTRAINT commerce_scenario_segment_pair CHECK (
    (segment_run_id IS NULL AND segment_key IS NULL AND segment_initial_task_id IS NULL) OR
    (segment_run_id IS NOT NULL AND segment_key IS NOT NULL AND segment_initial_task_id IS NOT NULL
        AND experiment_id IS NULL AND adjustment_pct IS NULL
        AND segment_key ~ '^(cluster:[1-6]|rule:(recent_repeat_high_spend|long_since_purchase|single_observed_order|other_observed))$'));

CREATE FUNCTION commerce_guard_segment_run() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP='DELETE' OR OLD.state='ready' THEN
        RAISE EXCEPTION 'segment run inputs/results are immutable' USING ERRCODE='23514';
    END IF;
    IF (NEW.tenant_id,NEW.dataset_id,NEW.version_id,NEW.job_id,NEW.as_of_date,NEW.lookback_days,
        NEW.config,NEW.config_sha256,NEW.feature_version,NEW.code_revision)
       IS DISTINCT FROM
       (OLD.tenant_id,OLD.dataset_id,OLD.version_id,OLD.job_id,OLD.as_of_date,OLD.lookback_days,
        OLD.config,OLD.config_sha256,OLD.feature_version,OLD.code_revision) THEN
        RAISE EXCEPTION 'segment input revisions require a new run' USING ERRCODE='23514';
    END IF;
    IF OLD.source_group_manifest_sha256 IS NOT NULL AND
        NEW.source_group_manifest_sha256 IS DISTINCT FROM OLD.source_group_manifest_sha256 THEN
        RAISE EXCEPTION 'resolved source-group manifest is immutable' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER commerce_segment_run_immutable BEFORE UPDATE OR DELETE ON commerce_segment_runs
    FOR EACH ROW EXECUTE FUNCTION commerce_guard_segment_run();

CREATE FUNCTION commerce_guard_segment_member() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE selected_tenant uuid; selected_run uuid; parent_state text;
BEGIN
    IF TG_OP='DELETE' THEN
        selected_tenant := OLD.tenant_id; selected_run := OLD.run_id;
    ELSE
        selected_tenant := NEW.tenant_id; selected_run := NEW.run_id;
    END IF;
    SELECT state INTO parent_state FROM commerce_segment_runs
        WHERE tenant_id=selected_tenant AND id=selected_run FOR UPDATE;
    IF parent_state IS DISTINCT FROM 'running' THEN
        RAISE EXCEPTION 'segment memberships may change only while their run is building' USING ERRCODE='23514';
    END IF;
    IF TG_OP='UPDATE' AND (NEW.tenant_id,NEW.run_id,NEW.customer_key) IS DISTINCT FROM
                         (OLD.tenant_id,OLD.run_id,OLD.customer_key) THEN
        RAISE EXCEPTION 'segment member cannot be reparented' USING ERRCODE='23514';
    END IF;
    IF TG_OP='DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER commerce_segment_member_immutable BEFORE INSERT OR UPDATE OR DELETE ON commerce_segment_members
    FOR EACH ROW EXECUTE FUNCTION commerce_guard_segment_member();

CREATE INDEX commerce_segment_runs_version ON commerce_segment_runs(tenant_id,version_id,id);
CREATE INDEX commerce_segment_members_cluster ON commerce_segment_members(tenant_id,run_id,cluster_no,id);
CREATE INDEX commerce_segment_members_rule ON commerce_segment_members(tenant_id,run_id,rule_segment,id);
CREATE INDEX commerce_scenarios_segment ON commerce_scenarios(tenant_id,segment_run_id,id);

DO $$
DECLARE relation_name text;
BEGIN
    FOREACH relation_name IN ARRAY ARRAY['commerce_segment_runs','commerce_segment_members','commerce_segment_labels'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY',relation_name);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY',relation_name);
        EXECUTE format(
            'CREATE POLICY tenant_isolation ON %I USING (tenant_id = NULLIF(current_setting(''app.tenant_id'',true),'''')::uuid) WITH CHECK (tenant_id = NULLIF(current_setting(''app.tenant_id'',true),'''')::uuid)',
            relation_name);
    END LOOP;
END $$;
COMMIT;

-- Service transactions also verify active roles, ready input versions, exact config
-- schemas, source-group exposure registration, member count conservation, cluster
-- range <= selected_k, label target existence, stored-file status and hashes, and
-- expected label/scenario revisions. Worker writes must match the live job lease.
-- Ready files/member records are never silently recomputed under an old run ID.
-- Segment action creation preallocates scenario/task UUIDs, inserts the scenario
-- with its initial-task ID, then inserts the task before committing the deferred FK.
