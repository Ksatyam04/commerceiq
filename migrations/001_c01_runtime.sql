-- Apply as the migration owner after shared/core.sql and schema.sql.
-- The psql variable runtime_role is the existing CommerceIQ login role.
BEGIN;

GRANT USAGE ON SCHEMA :"app_schema" TO :"runtime_role";

GRANT SELECT ON tenants, users, memberships, auth_sessions, preauth_csrf TO :"runtime_role";
GRANT INSERT ON tenants, users, memberships, auth_sessions, preauth_csrf TO :"runtime_role";
GRANT UPDATE (role, active) ON memberships TO :"runtime_role";
GRANT UPDATE (revoked_at) ON auth_sessions TO :"runtime_role";
GRANT UPDATE (consumed_at) ON preauth_csrf TO :"runtime_role";
GRANT DELETE ON preauth_csrf TO :"runtime_role";

GRANT SELECT, INSERT ON idempotency_records TO :"runtime_role";
GRANT DELETE ON idempotency_records TO :"runtime_role";
GRANT INSERT ON audit_events TO :"runtime_role";

GRANT SELECT ON commerce_datasets TO :"runtime_role";
GRANT INSERT (tenant_id, name, currency, timezone_basis, timezone_name, created_by)
    ON commerce_datasets TO :"runtime_role";
GRANT UPDATE (name, revision, archived) ON commerce_datasets TO :"runtime_role";
-- The existing publication-pointer trigger reads these when patching a published dataset.
GRANT SELECT ON commerce_versions, commerce_quality_findings, commerce_quality_reviews TO :"runtime_role";

COMMIT;
