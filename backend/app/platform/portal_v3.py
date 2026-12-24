"""Employee portal sessions and live, project-scoped action grants."""

import hashlib
import json
import secrets
from contextlib import closing, contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from threading import Lock
from time import monotonic
from unicodedata import normalize

from fastapi import Depends, Header, HTTPException

from app.core.config import get_settings
from app.platform import auth, store

# Only trusted insurer middleware may bind this per-request identity after authentication.
# No header, cookie, query parameter or form field can select an employee.
verified_employee: ContextVar[str | None] = ContextVar("verified_employee", default=None)
ACTIONS = frozenset({"read", "research", "publish", "sales", "handoff", "team", "details"})


def reject(status, message):
    raise HTTPException(status, detail={"message": message})


# Per-process limits for failed and in-flight attempts behind a shared reverse proxy.
_attempts = {}
_attempt_lock = Lock()


@contextmanager
def login_attempt(peer, username):
    normalized = normalize("NFKC", username).strip().casefold()
    account = hashlib.sha256(normalized.encode()).digest()
    limits = {(peer, account): 10, (peer, None): 120}
    now = monotonic()
    with _attempt_lock:
        if len(_attempts) >= 4096:
            for key in [key for key, (end, _) in _attempts.items() if end <= now]:
                del _attempts[key]
            if len(_attempts) >= 4096 and (peer, account) not in _attempts:
                reject(429, "登录过于频繁，请稍后再试")
        reservations = {}
        for key, limit in limits.items():
            end, count = _attempts.get(key, (0, 0))
            if end <= now:
                end, count = now + 60, 0
            if count >= limit:
                reject(429, "登录过于频繁，请稍后再试")
            reservations[key] = (end, count + 1)
        _attempts.update(reservations)
    yield
    # Only successful logins release reservations. Failures expire with the window.
    with _attempt_lock:
        for key, (end, _) in reservations.items():
            if key in _attempts and _attempts[key][0] == end:
                _attempts[key] = (end, _attempts[key][1] - 1)


def _local_portal():
    settings = get_settings()
    return settings.app_env == "demo" and "app_env" in settings.model_fields_set


# Explicit demo account bindings. A role alone never selects an employee.
EMPLOYEE_ACCOUNTS = {
    "EMP-001": ("USR-OPERATOR", "operator"),
    "EMP-002": ("USR-REVIEWER", "reviewer"),
    "EMP-003": ("USR-EMP-003", "operator"),
    "EMP-004": ("USR-EMP-004", "operator"),
}


def portal_available():
    return not _local_portal() and bool(verified_employee.get())


def account_user(conn, employee_id):
    binding = EMPLOYEE_ACCOUNTS.get(employee_id)
    if not binding:
        reject(403, "当前账号没有员工授权")
    account = conn.execute(
        "SELECT id,role,name FROM platform_users WHERE id=?", (binding[0],)
    ).fetchone()
    if not account or (account["id"], account["role"]) != binding:
        reject(403, "当前账号没有员工授权")
    return {**employee(conn, employee_id), "display_name": account["name"]}


def employee(conn, employee_id):
    row = conn.execute(
        "SELECT employee_id,organization,project_id,actions FROM v8_employees "
        "WHERE employee_id=? AND enabled=1",
        (employee_id,),
    ).fetchone()
    if not row or row["employee_id"] != employee_id or not row["project_id"]:
        reject(403, "当前员工没有项目授权")
    try:
        grants = json.loads(row["actions"])
    except (TypeError, ValueError):
        grants = None
    if not isinstance(grants, list) or not all(isinstance(a, str) for a in grants):
        reject(403, "无法核实当前员工授权")
    if "read" not in grants:
        reject(403, "当前员工没有项目访问权限")
    return {
        "id": employee_id,
        "organization": row["organization"],
        "project_ids": [row["project_id"]],
        "actions": [a for a in grants if a in ACTIONS],
    }


def digest(token):
    # Exclude pre-login sessions and prevent reuse across authentication modes.
    domain = b"v3:password" if _local_portal() else b"v3:portal"
    return hashlib.sha256(domain + b":" + token.encode()).hexdigest()


def issue(username=None, password=None):
    if _local_portal():
        if not username or not password:
            reject(401, "请使用员工账号登录")
        # Avoid holding the shared business lock during password derivation.
        with closing(store.connect()) as conn:
            account = auth.authenticate(conn, username, password)
        binding = (account["id"], account["role"])
        employee_id = next((k for k, v in EMPLOYEE_ACCOUNTS.items() if v == binding), None)
        if not employee_id:
            reject(403, "当前账号没有员工授权")
    else:
        if not portal_available() or username is not None or password is not None:
            reject(401, "请从员工门户进入")
        employee_id = verified_employee.get()

    token = secrets.token_urlsafe(32)
    expires = (datetime.now(UTC) + timedelta(hours=8)).isoformat()
    with store.transaction() as conn:
        user = account_user(conn, employee_id) if _local_portal() else employee(conn, employee_id)
        conn.execute(
            "INSERT INTO v3_sessions (token_hash,persona,expires_at) VALUES (?,?,?)",
            (digest(token), employee_id, expires),
        )
    return {"token": token, "user": user, "expires_at": expires}


def session_info(authorization: str = Header(default="")):
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        reject(401, "请先登录")
    with closing(store.connect()) as conn:
        row = conn.execute(
            "SELECT persona,expires_at FROM v3_sessions WHERE token_hash=?", (digest(token),)
        ).fetchone()
        try:
            active = row and datetime.fromisoformat(row["expires_at"]) > datetime.now(UTC)
        except (TypeError, ValueError):
            active = False
        if not active:
            reject(401, "员工会话已失效")
        employee_id = row["persona"]
        local = _local_portal()
        if not local and (not portal_available() or verified_employee.get() != employee_id):
            reject(401, "员工身份与会话不符")
        try:
            user = account_user(conn, employee_id) if local else employee(conn, employee_id)
        except HTTPException as exc:
            # Only loss of the underlying identity or read grant invalidates this token.
            if exc.status_code != 403:
                raise
            revoke(authorization)
            reject(401, "员工会话已失效")
        return {"user": user, "expires_at": row["expires_at"]}


def revoke(authorization):
    with store.transaction() as conn:
        conn.execute(
            "DELETE FROM v3_sessions WHERE token_hash=?", (digest(authorization.partition(" ")[2]),)
        )


def require_employee(project_id: str = "PRJ-001", session: dict = Depends(session_info)):
    user = session["user"]
    if project_id not in user["project_ids"] or "read" not in user["actions"]:
        reject(403, "当前员工无此项目授权")
    return {**user, "project_id": project_id}


def require_sales(user: dict = Depends(require_employee)):
    if "sales" not in user["actions"]:
        reject(403, "当前员工无展业授权")
    return user


def require_handoff(user: dict = Depends(require_sales)):
    if "handoff" not in user["actions"]:
        reject(403, "当前员工无交接授权")
    return user


def require_research(user: dict = Depends(require_employee)):
    if "research" not in user["actions"]:
        reject(403, "当前员工无研究授权")
    return user


def require_publish(user: dict = Depends(require_research)):
    if "publish" not in user["actions"]:
        reject(403, "当前员工无发布授权")
    return user
