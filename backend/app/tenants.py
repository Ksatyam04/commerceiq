"""Membership authorization and tenant-scoped transaction helpers."""

import json
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.encoders import jsonable_encoder
from psycopg.types.json import Jsonb

from .auth import digest, require_mutation, require_session
from .db import bind_tenant
from .http_contract import (
    CsrfHeader, IdempotencyKey, Limit, MemberAdd, MemberChange, MemberPage,
    Membership, Problem, Tenant, TenantCreate, not_found, page,
)

router = APIRouter()
TENANT_PATH = "/api/v1/tenants/{tenant_id}"
WRITE_ROLES = ("owner", "editor")


def advisory_lock(conn, key: str):
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (key,))


def authorize_tenant(conn, request: Request, tenant_id: UUID, *, roles=(), csrf_token=None, manage=False):
    principal = (require_mutation(conn, request, csrf_token) if roles else require_session(conn, request))
    query = "SELECT role FROM memberships WHERE tenant_id = %s AND user_id = %s AND active"
    args = (tenant_id, principal["id"])
    if manage:
        # Check membership before taking a lock for a client-supplied tenant ID.
        if not conn.execute(query, args).fetchone():
            raise not_found()
        advisory_lock(conn, f"memberships:{tenant_id}")
    member = conn.execute(query + (" FOR SHARE" if roles else ""), args).fetchone()
    if not member:
        raise not_found()
    if roles and member["role"] not in roles:
        raise Problem(403, "ROLE_FORBIDDEN", "Your tenant role cannot perform this action.")
    bind_tenant(conn, tenant_id)
    return principal["id"]


def audit(conn, request: Request, tenant_id: UUID, actor: UUID, action: str, kind: str, resource_id: UUID):
    conn.execute("""
        INSERT INTO audit_events (tenant_id, actor_id, action, resource_kind, resource_id, trace_id)
        VALUES (%s, %s, %s, %s, %s, %s)
    """, (tenant_id, actor, action, kind, resource_id, request.state.trace_id))


def emit_tenant_event(conn, tenant_id, topic, payload):
    # Serialize event ID assignment with commit order for this tenant's SSE cursor.
    advisory_lock(conn, f"ingestion-events:{tenant_id}")
    conn.execute("""
        INSERT INTO tenant_events (tenant_id, topic, payload) VALUES (%s, %s, %s)
    """, (tenant_id, topic, Jsonb(payload)))


def idempotent(conn, tenant_id: UUID, actor: UUID, operation: str, key: str, payload, status: int, write,
               *, replay_flag=False):
    scope = (tenant_id, actor, operation, key)
    request_hash = digest(json.dumps(payload, sort_keys=True, separators=(",", ":")))
    advisory_lock(conn, f"idempotency:{tenant_id}:{actor}:{operation}:{key}")
    existing = conn.execute("""
        SELECT request_hash, response_body, expires_at > clock_timestamp() AS fresh
        FROM idempotency_records
        WHERE tenant_id = %s AND principal_id = %s AND operation = %s AND key = %s
    """, scope).fetchone()
    if existing and existing["fresh"]:
        if existing["request_hash"] != request_hash:
            raise Problem(409, "IDEMPOTENCY_CONFLICT", "The key already belongs to a different request.")
        return {**existing["response_body"], "replayed": True} if replay_flag else existing["response_body"]
    if existing:
        conn.execute("""
            DELETE FROM idempotency_records
            WHERE tenant_id = %s AND principal_id = %s AND operation = %s AND key = %s
        """, scope)
    result = write()
    conn.execute("""
        INSERT INTO idempotency_records
            (tenant_id, principal_id, operation, key, request_hash, response_status, response_body, expires_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, clock_timestamp() + interval '1 day')
    """, (*scope, request_hash, status, Jsonb(jsonable_encoder(result))))
    return result


@router.post("/api/v1/tenants", status_code=201, response_model=Tenant, operation_id="createTenant")
def create_tenant(request: Request, body: TenantCreate, csrf_token: CsrfHeader = None):
    with request.app.state.connect() as conn:
        actor = require_mutation(conn, request, csrf_token)["id"]
        tenant = conn.execute("""
            INSERT INTO tenants (name) VALUES (%s) RETURNING id, name, created_at
        """, (body.name,)).fetchone()
        conn.execute("""
            INSERT INTO memberships (tenant_id, user_id, role) VALUES (%s, %s, 'owner')
        """, (tenant["id"], actor))
        bind_tenant(conn, tenant["id"])
        audit(conn, request, tenant["id"], actor, "tenant.create", "tenant", tenant["id"])
        return tenant


@router.get(TENANT_PATH + "/memberships", response_model=MemberPage, operation_id="listMembers")
def list_members(request: Request, tenant_id: UUID, cursor: UUID | None = None, limit: Limit = 25):
    with request.app.state.connect() as conn:
        authorize_tenant(conn, request, tenant_id)
        rows = conn.execute("""
            SELECT m.tenant_id, t.name AS tenant_name, m.user_id, m.role, m.active
            FROM memberships m JOIN tenants t ON t.id = m.tenant_id
            WHERE m.tenant_id = %s AND (%s::uuid IS NULL OR m.user_id > %s)
            ORDER BY m.user_id LIMIT %s
        """, (tenant_id, cursor, cursor, limit + 1)).fetchall()
        return page(rows, limit, "user_id")


@router.post(TENANT_PATH + "/memberships", status_code=201, response_model=Membership, operation_id="addMember")
def add_member(request: Request, tenant_id: UUID, body: MemberAdd,
               idempotency_key: IdempotencyKey, csrf_token: CsrfHeader = None):
    with request.app.state.connect() as conn:
        actor = authorize_tenant(conn, request, tenant_id, roles=("owner",), csrf_token=csrf_token, manage=True)

        def write():
            member = conn.execute("""
                INSERT INTO memberships (tenant_id, user_id, role)
                SELECT t.id, u.id, %s FROM tenants t CROSS JOIN users u
                WHERE t.id = %s AND lower(u.email) = %s AND u.disabled_at IS NULL
                ON CONFLICT DO NOTHING
                RETURNING tenant_id, (SELECT name FROM tenants WHERE id = %s) AS tenant_name, user_id, role, active
            """, (body.role, tenant_id, body.email.lower(), tenant_id)).fetchone()
            if not member:
                raise Problem(409, "MEMBERSHIP_UNAVAILABLE", "Unable to add that membership.")
            audit(conn, request, tenant_id, actor, "membership.add", "membership", member["user_id"])
            return member

        payload = {"email": body.email.lower(), "role": body.role}
        return idempotent(conn, tenant_id, actor, "membership.add", idempotency_key, payload, 201, write)


@router.patch(TENANT_PATH + "/memberships/{user_id}", response_model=Membership, operation_id="changeMember")
def change_member(request: Request, tenant_id: UUID, user_id: UUID, body: MemberChange,
                  idempotency_key: IdempotencyKey, csrf_token: CsrfHeader = None):
    with request.app.state.connect() as conn:
        actor = authorize_tenant(conn, request, tenant_id, roles=("owner",), csrf_token=csrf_token, manage=True)

        def write():
            old = conn.execute("""
                SELECT role, active FROM memberships WHERE tenant_id = %s AND user_id = %s
            """, (tenant_id, user_id)).fetchone()
            if not old:
                raise not_found()
            if old["role"] == "owner" and old["active"] and (body.role != "owner" or not body.active):
                other_owner = conn.execute("""
                    SELECT 1 FROM memberships WHERE tenant_id = %s AND user_id <> %s AND role = 'owner' AND active
                """, (tenant_id, user_id)).fetchone()
                if not other_owner:
                    raise Problem(409, "LAST_OWNER", "The tenant must keep an active owner.")
            member = conn.execute("""
                UPDATE memberships SET role = %s, active = %s WHERE tenant_id = %s AND user_id = %s
                RETURNING tenant_id, (SELECT name FROM tenants WHERE id = %s) AS tenant_name, user_id, role, active
            """, (body.role, body.active, tenant_id, user_id, tenant_id)).fetchone()
            audit(conn, request, tenant_id, actor, "membership.update", "membership", user_id)
            return member

        payload = {**body.model_dump(), "user_id": str(user_id)}
        return idempotent(conn, tenant_id, actor, "membership.update", idempotency_key, payload, 200, write)
