"""Serialize forecast outcome access and one-time reservations before reading labels."""

from datetime import date

from psycopg.types.json import Jsonb

from .forecast import checksum, days
from .http_contract import Problem
from .tenants import advisory_lock

# C03 preserves physical lineage, but no verified business-source aliases.
# A tenant-wide date fence conservatively covers alternate product/country
# filters, new datasets, renamed products and reformatted uploads on those days.
FAMILY = "forecast:unresolved-tenant-source"


def gate(conn, tenant):
    advisory_lock(conn, f"forecast-exposure:{tenant}")


def inspect(conn, tenant, actor, version_id, filters, access_path):
    gate(conn, tenant)
    conn.execute("""
        INSERT INTO commerce_forecast_inspections
            (tenant_id, version_id, recorded_by, first_day, last_day, access_path)
        VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING
    """, (tenant, version_id, actor, filters.date_from or date.min,
          filters.date_to or date.max, access_path))


def group_keys(products, start, end):
    return sorted(checksum([product, day.isoformat()])
                  for day in days(start, end) for product in [None, *products])


def lock_groups(conn, tenant, keys):
    gate(conn, tenant)
    # The tenant gate also protects unbounded inspection ranges. Acquire the
    # individual group locks in stable order for all finite exposure writes.
    conn.execute("""
        SELECT pg_advisory_xact_lock(hashtextextended(%s || key, 0))
        FROM (SELECT key FROM unnest(%s::text[]) AS key ORDER BY key) AS ordered_keys
    """, (f"{tenant}:{FAMILY}:", keys))


def ensure_unexposed(conn, tenant, keys, start, end):
    found = conn.execute("""
        SELECT EXISTS (
            SELECT 1 FROM commerce_evaluation_exposures
            WHERE tenant_id = %s AND source_family_key = %s AND canonical_group_sha256 = ANY(%s::bpchar[])
        ) OR EXISTS (
            SELECT 1 FROM commerce_forecast_inspections
            WHERE tenant_id = %s AND first_day <= %s AND last_day >= %s
        ) AS exposed
    """, (tenant, FAMILY, keys, tenant, end, start)).fetchone()["exposed"]
    if found:
        raise Problem(409, "HOLDOUT_EXPOSED", "The final dates overlap recorded exposure in this workspace.")


def record(conn, tenant, actor, job_id, keys, kind, provenance, bundle_hash=None):
    conn.execute("""
        INSERT INTO commerce_evaluation_exposures
            (tenant_id, source_family_key, canonical_group_sha256, exposure_kind,
             job_id, recorded_by, evaluation_bundle_sha256, provenance)
        SELECT %s, %s, key, %s, %s, %s, %s, %s FROM unnest(%s::text[]) AS key
    """, (tenant, FAMILY, kind, job_id, actor, bundle_hash, Jsonb(provenance), keys))
