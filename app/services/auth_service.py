import hashlib
import hmac
import secrets
import time
from threading import Lock, BoundedSemaphore
from uuid import UUID, uuid4

import jwt

from app.services import access, is_int32, write_transaction


TTL = 8 * 3600
ISSUER = "paperops"
AUDIENCE = "paperops-api"
_slots = BoundedSemaphore(4)
_lock = Lock()
_failures = {}


class Throttled(Exception):
    pass


def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    with _slots:
        digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=32768, r=8, p=3,
                                maxmem=64 * 1024 * 1024, dklen=32)
    return "scrypt-v1$" + salt + "$" + digest.hex()


def matches(password, stored):
    candidate = password_hash(password, stored.split("$")[1] if stored and stored.startswith("scrypt-v1$") else None)
    return hmac.compare_digest(candidate, stored or "")


def create(body, *, bootstrap=False):
    if not bootstrap:
        access.require_admin()
    hashed = password_hash(body.password.get_secret_value())
    with write_transaction() as conn, conn.cursor() as cur:
        if bootstrap:
            cur.execute("LOCK TABLE account_users IN EXCLUSIVE MODE")
            cur.execute("SELECT 1 FROM account_users LIMIT 1")
            if cur.fetchone():
                raise access.Conflict("管理员已初始化")
        cur.execute("""
            INSERT INTO account_users(username,password_hash,admin) VALUES (%s,%s,%s)
            ON CONFLICT DO NOTHING RETURNING id,username,admin,enabled
        """, (body.username, hashed, bootstrap))
        user = cur.fetchone()
        if not user:
            raise access.Conflict("该用户名已被使用")
        if bootstrap:
            cur.execute("UPDATE agent_runs SET actor_id=%s WHERE actor_id IS NULL", (user["id"],))
        return user


def initialized():
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("SELECT 1 FROM account_users LIMIT 1")
        return bool(cur.fetchone())


def issue(cur, user_id):
    cur.execute("SELECT signing_key FROM account_key")
    key = cur.fetchone()["signing_key"]
    now = int(time.time())
    claims = {"sub": str(user_id), "jti": str(uuid4()), "iat": now, "exp": now + TTL,
              "iss": ISSUER, "aud": AUDIENCE}
    cur.execute("DELETE FROM account_sessions WHERE expires_at<=now()")
    cur.execute("INSERT INTO account_sessions VALUES (%s,%s,to_timestamp(%s))",
                (claims["jti"], user_id, claims["exp"]))
    return {"access_token": jwt.encode(claims, key, algorithm="HS256"), "token_type": "bearer",
            "expires_in": TTL}


def login(body, host):
    pair = (host, body.username)
    now = time.monotonic()
    with _lock:
        for k, (_, until) in list(_failures.items()):
            if until <= now:
                del _failures[k]
        count, until = _failures.get(pair, (0, now + 60))
        if count >= 6 or len(_failures) >= 2048:
            raise Throttled
        _failures[pair] = (count + 1, until)
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("SELECT id,password_hash,enabled FROM account_users WHERE username=%s FOR SHARE", (body.username,))
        row = cur.fetchone()
        if not matches(body.password.get_secret_value(), row and row["password_hash"]) or not row["enabled"]:
            return None
        with _lock:
            _failures.pop(pair, None)
        return issue(cur, row["id"])


def authenticate(token):
    if not token or len(token) > 2048:
        return None
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("SELECT signing_key FROM account_key")
        try:
            claims = jwt.decode(token, cur.fetchone()["signing_key"], algorithms=["HS256"],
                                audience=AUDIENCE, issuer=ISSUER,
                                options={"require": ["sub", "jti", "exp", "iat", "iss", "aud"]})
            user_id, jti = int(claims["sub"]), str(UUID(claims["jti"]))
        except (jwt.InvalidTokenError, ValueError, TypeError, AttributeError, OverflowError):
            return None
        if not is_int32(user_id):
            return None
        cur.execute("""
            SELECT u.id,u.username,u.admin FROM account_sessions s JOIN account_users u ON u.id=s.user_id
            WHERE s.jti=%s AND s.user_id=%s AND s.expires_at>now() AND u.enabled
        """, (jti, user_id))
        user = cur.fetchone()
        if not user:
            return None
        cur.execute("SELECT paper_id,role FROM project_members WHERE user_id=%s", (user_id,))
        return access.Principal(**user, jti=jti, roles={r["paper_id"]: r["role"] for r in cur.fetchall()})


def logout():
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM account_sessions WHERE jti=%s", (access.current.get().jti,))


def accounts():
    access.require_admin()
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("SELECT id,username,admin,enabled FROM account_users ORDER BY id")
        return cur.fetchall()


def update(user_id, body, *, own=False):
    if not own:
        access.require_admin()
    if not is_int32(user_id):
        raise access.NotVisible
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("SELECT admin,password_hash FROM account_users WHERE id=%s FOR UPDATE", (user_id,))
        row = cur.fetchone()
        if not row:
            raise access.NotVisible
        if own:
            if user_id != access.actor() or not matches(body.current.get_secret_value(), row["password_hash"]):
                raise access.Forbidden
        elif row["admin"]:
            raise access.Forbidden
        new_hash = password_hash(body.password.get_secret_value()) if body.password is not None else None
        cur.execute("""
            UPDATE account_users SET enabled=coalesce(%s,enabled),password_hash=coalesce(%s,password_hash)
            WHERE id=%s RETURNING id,username,enabled,admin
        """, (None if own else body.enabled, new_hash, user_id))
        changed = cur.fetchone()
        cur.execute("DELETE FROM account_sessions WHERE user_id=%s", (user_id,))
        return changed


def members(pid, change=None, remove=None):
    access.require(pid, "owner")
    if not is_int32(pid) or remove is not None and not is_int32(remove):
        raise access.NotVisible
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("SELECT id FROM papers WHERE id=%s FOR UPDATE", (pid,))
        if not cur.fetchone():
            raise access.NotVisible
        if change or remove is not None:
            if change:
                cur.execute("SELECT id,admin FROM account_users WHERE username=%s AND enabled", (change.username,))
            else:
                cur.execute("SELECT id,admin FROM account_users WHERE id=%s", (remove,))
            user = cur.fetchone()
            if not user or user["admin"]:
                raise access.NotVisible
            uid = user["id"]
            cur.execute("SELECT role FROM project_members WHERE user_id=%s AND paper_id=%s", (uid, pid))
            prior = cur.fetchone()
            if not access.current.get().admin:
                cur.execute("SELECT 1 FROM project_members WHERE user_id=%s AND paper_id=%s AND role='owner'",
                            (access.actor(), pid))
                if not cur.fetchone() or (prior and prior["role"] == "owner") or (change and change.role == "owner"):
                    raise access.Forbidden
            if change:
                cur.execute("""
                    INSERT INTO project_members(user_id,paper_id,role) VALUES (%s,%s,%s)
                    ON CONFLICT (paper_id,user_id) DO UPDATE SET role=excluded.role
                """, (uid, pid, change.role))
            elif prior:
                cur.execute("DELETE FROM project_members WHERE user_id=%s AND paper_id=%s", (uid,pid))
            else:
                raise access.NotVisible
        cur.execute("""
            SELECT u.id,u.username,m.role,u.enabled FROM project_members m
            JOIN account_users u ON u.id=m.user_id WHERE m.paper_id=%s ORDER BY u.id
        """, (pid,))
        return cur.fetchall()
