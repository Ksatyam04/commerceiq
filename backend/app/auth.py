"""Cookie sessions, CSRF and the user-scoped identity gateway."""

import hashlib
import re
import secrets
from collections import deque
from threading import Lock
from time import monotonic

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import APIRouter, Request, Response

from .http_contract import Credentials, CsrfHeader, CsrfToken, Identity, Problem

SESSION_COOKIE = "commerceiq_session"
PREAUTH_COOKIE = "commerceiq_preauth"
SESSION_SECONDS = 12 * 60 * 60
PREAUTH_SECONDS = 10 * 60
TOKEN = re.compile(r"[0-9a-f]{64}")
PASSWORDS = PasswordHasher()
router = APIRouter()


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def csrf_for(cookie: str) -> str:
    return digest("commerceiq:csrf:v1:" + cookie)


def cookie_token(request: Request, name: str) -> str | None:
    value = request.cookies.get(name, "")
    return value if TOKEN.fullmatch(value) else None


def reject_csrf():
    return Problem(403, "CSRF_INVALID", "A valid CSRF token and browser origin are required.")


def check_origin(request: Request, *, required: bool = True) -> None:
    origin = request.headers.get("origin")
    fetch_site = request.headers.get("sec-fetch-site")
    if origin is None and not required and fetch_site in (None, "same-origin", "none"):
        return
    if origin != request.app.state.settings.origin:
        raise reject_csrf()


def check_csrf_hash(presented: str | None, expected_hash: str) -> None:
    if not presented or not TOKEN.fullmatch(presented) or not secrets.compare_digest(digest(presented), expected_hash):
        raise reject_csrf()


def csrf_cookie(response: Response, request: Request, name: str, value: str, seconds: int) -> None:
    response.set_cookie(name, value, max_age=seconds, httponly=True, samesite="lax",
                        secure=request.app.state.settings.origin.startswith("https://"))


def clear_cookie(response: Response, request: Request, name: str) -> None:
    response.delete_cookie(name, httponly=True, samesite="lax",
                           secure=request.app.state.settings.origin.startswith("https://"))


def session(conn, token: str | None, *, lock: bool = False):
    if token is None:
        return None
    query = """
        SELECT u.id, u.email, s.csrf_hash, s.expires_at FROM auth_sessions s
        JOIN users u ON u.id = s.user_id
        WHERE s.token_hash = %s AND s.expires_at > clock_timestamp()
          AND s.revoked_at IS NULL AND u.disabled_at IS NULL
    """
    if lock:
        query += "FOR UPDATE OF s"
    return conn.execute(query, (digest(token),)).fetchone()


def require_session(conn, request: Request, *, mutation: bool = False):
    principal = session(conn, cookie_token(request, SESSION_COOKIE), lock=mutation)
    if principal is None:
        raise Problem(401, "AUTH_REQUIRED", "Sign in to continue.")
    return principal


def require_mutation(conn, request: Request, csrf_token: str | None):
    principal = require_session(conn, request, mutation=True)
    check_origin(request)
    check_csrf_hash(csrf_token, principal["csrf_hash"])
    return principal


def identity(conn, user):
    memberships = conn.execute("""
        SELECT m.tenant_id, t.name AS tenant_name, m.user_id, m.role, m.active
        FROM memberships m JOIN tenants t ON t.id = m.tenant_id
        WHERE m.user_id = %s AND m.active
        ORDER BY m.tenant_id
        LIMIT 100
    """, (user["id"],)).fetchall()
    return {"user": {"id": user["id"], "email": user["email"]}, "memberships": memberships}


class AuthRateLimit:
    """Bound unauthenticated work in the single local API process."""

    def __init__(self):
        self.requests = {"csrf": deque(), "credentials": deque()}
        self.lock = Lock()

    def check(self, action: str, limit: int) -> None:
        with self.lock:
            now = monotonic()
            requests = self.requests[action]
            while requests and requests[0] <= now - 60:
                requests.popleft()
            if len(requests) >= limit:
                raise Problem(429, "AUTH_RATE_LIMIT", "Wait before trying again.")
            requests.append(now)


@router.get("/api/v1/auth/csrf", response_model=CsrfToken, operation_id="getCsrf")
def get_csrf(request: Request, response: Response):
    check_origin(request, required=False)
    token = cookie_token(request, SESSION_COOKIE)
    with request.app.state.connect() as conn:
        principal = session(conn, token)
        if principal:
            return {"csrf_token": csrf_for(token), "expires_at": principal["expires_at"]}

        request.app.state.auth_limit.check("csrf", 120)
        preauth = cookie_token(request, PREAUTH_COOKIE)
        existing = conn.execute("""
            SELECT expires_at FROM preauth_csrf WHERE token_hash = %s AND consumed_at IS NULL
              AND expires_at > clock_timestamp()
        """, (digest(preauth),)).fetchone() if preauth else None
        if existing:
            return {"csrf_token": csrf_for(preauth), **existing}

        conn.execute("""
            DELETE FROM preauth_csrf WHERE token_hash IN (
                SELECT token_hash FROM preauth_csrf WHERE expires_at <= clock_timestamp() LIMIT 100
            )
        """)
        preauth = secrets.token_hex(32)
        expiration = conn.execute("""
            INSERT INTO preauth_csrf (token_hash, expires_at)
            VALUES (%s, clock_timestamp() + %s * interval '1 second') RETURNING expires_at
        """, (digest(preauth), PREAUTH_SECONDS)).fetchone()
    csrf_cookie(response, request, PREAUTH_COOKIE, preauth, PREAUTH_SECONDS)
    return {"csrf_token": csrf_for(preauth), **expiration}


def consume_preauth(conn, request: Request, csrf_token: str | None):
    preauth = cookie_token(request, PREAUTH_COOKIE)
    if preauth is None:
        raise reject_csrf()
    check_csrf_hash(csrf_token, digest(csrf_for(preauth)))
    consumed = conn.execute("""
        UPDATE preauth_csrf SET consumed_at = clock_timestamp()
        WHERE token_hash = %s AND consumed_at IS NULL AND expires_at > clock_timestamp()
        RETURNING token_hash
    """, (digest(preauth),)).fetchone()
    if not consumed:
        raise reject_csrf()
    # A failed credential attempt still spends this anonymous token.
    conn.commit()


def credentials(request: Request, response: Response, body: Credentials, csrf_token: str | None, *, register: bool):
    check_origin(request)
    request.app.state.auth_limit.check("credentials", 20)
    old_token = cookie_token(request, SESSION_COOKIE)
    email = body.email.lower()
    with request.app.state.connect() as conn:
        current = session(conn, old_token, lock=True)
        if current:
            check_csrf_hash(csrf_token, current["csrf_hash"])
        else:
            consume_preauth(conn, request, csrf_token)

        if register:
            user = conn.execute("""
                INSERT INTO users (email, password_hash) VALUES (%s, %s)
                ON CONFLICT (lower(email)) DO NOTHING RETURNING id, email
            """, (email, PASSWORDS.hash(body.password))).fetchone()
            if not user:
                raise Problem(409, "REGISTRATION_UNAVAILABLE", "Unable to register with those credentials.")
        else:
            user = conn.execute("""
                SELECT id, email, password_hash FROM users WHERE lower(email) = %s AND disabled_at IS NULL
            """, (email,)).fetchone()
            try:
                PASSWORDS.verify(user["password_hash"] if user else request.app.state.dummy_hash, body.password)
            except VerifyMismatchError:
                user = None
            if not user:
                raise Problem(401, "INVALID_CREDENTIALS", "The credentials could not be verified.")

        if current:
            revoke(conn, old_token)
        token = secrets.token_hex(32)
        conn.execute("""
            INSERT INTO auth_sessions (token_hash, user_id, csrf_hash, expires_at)
            VALUES (%s, %s, %s, clock_timestamp() + %s * interval '1 second')
        """, (digest(token), user["id"], digest(csrf_for(token)), SESSION_SECONDS))
        result = identity(conn, user)
    csrf_cookie(response, request, SESSION_COOKIE, token, SESSION_SECONDS)
    clear_cookie(response, request, PREAUTH_COOKIE)
    return result


def revoke(conn, token: str):
    conn.execute("UPDATE auth_sessions SET revoked_at = clock_timestamp() WHERE token_hash = %s", (digest(token),))


@router.post("/api/v1/auth/register", status_code=201, response_model=Identity, operation_id="register")
def register_account(request: Request, response: Response, body: Credentials, csrf_token: CsrfHeader = None):
    return credentials(request, response, body, csrf_token, register=True)


@router.post("/api/v1/auth/login", response_model=Identity, operation_id="login")
def login(request: Request, response: Response, body: Credentials, csrf_token: CsrfHeader = None):
    return credentials(request, response, body, csrf_token, register=False)


@router.post("/api/v1/auth/logout", status_code=204, operation_id="logout")
def logout(request: Request, csrf_token: CsrfHeader = None):
    with request.app.state.connect() as conn:
        require_mutation(conn, request, csrf_token)
        revoke(conn, cookie_token(request, SESSION_COOKIE))
    response = Response(status_code=204)
    clear_cookie(response, request, SESSION_COOKIE)
    clear_cookie(response, request, PREAUTH_COOKIE)
    return response


@router.get("/api/v1/me", response_model=Identity, operation_id="getMe")
def get_identity(request: Request):
    with request.app.state.connect() as conn:
        return identity(conn, require_session(conn, request))
