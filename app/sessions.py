"""Revocable browser sessions. Only a digest of the opaque cookie is persisted."""
import hashlib
from http.cookies import CookieError, SimpleCookie
import re
import secrets

from .db import database
from .store import Problem

NAME = "__Host-inspection"
LIFETIME = 8 * 60 * 60


def digest(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def current_key(env):
    cookie = SimpleCookie()
    try:
        cookie.load(env.get("HTTP_COOKIE", ""))
    except CookieError:
        return None
    value = cookie.get(NAME)
    if value and re.fullmatch(r"[0-9a-f]{64}", value.value):
        return digest(value.value)
    return None


def membership(key):
    if key is None:
        return None
    with database() as db:
        return db.execute("""SELECT m.actor, m.site, m.officer FROM web_sessions s
                             JOIN memberships m ON m.actor=s.actor
                             WHERE s.token_digest=%s AND s.expires_at>now()""", (key,)).fetchone()


def cookie(token, age):
    return f"{NAME}={token}; Path=/; Max-Age={age}; HttpOnly; Secure; SameSite=Strict"


def login(actor, previous):
    token = secrets.token_hex(32)
    with database(True) as db:
        db.execute("DELETE FROM web_sessions WHERE expires_at<=now() OR token_digest=%s", (previous,))
        inserted = db.execute("""INSERT INTO web_sessions(token_digest, actor, expires_at)
                                 SELECT %s, actor, now() + make_interval(secs => %s)
                                 FROM memberships WHERE actor=%s RETURNING actor""",
                              (digest(token), LIFETIME, actor)).fetchone()
        if inserted is None:
            raise Problem(403, "该账号尚未分配项目。")
    return cookie(token, LIFETIME)


def logout(key):
    if key is not None:
        with database(True) as db:
            db.execute("DELETE FROM web_sessions WHERE token_digest=%s", (key,))
    return cookie("", 0)
