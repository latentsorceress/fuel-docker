"""User accounts. Each user has their own diary database; the shared USDA food database is common.

Sign-in is HTTP Basic (username + password), checked against data/auth.db (PBKDF2 hashes).
Sign-in is on as soon as at least one account exists. Manage accounts in Settings -> Account (admins), or:

    docker compose exec fuel python -m app.users add alice
    docker compose exec fuel python -m app.users passwd alice   # asks twice
    docker compose exec fuel python -m app.users list
"""
import getpass
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import sys
import time

DATA = os.environ.get("FUEL_DATA", "/data")
AUTH_DB = os.environ.get("FUEL_AUTH_DB", os.path.join(DATA, "auth.db"))
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
ITER = 200_000


class UserError(Exception):
    pass


_ready = False


def _db():
    global _ready
    db = sqlite3.connect(AUTH_DB)
    db.row_factory = sqlite3.Row
    if not _ready:
        os.makedirs(os.path.dirname(AUTH_DB), exist_ok=True)
        db.execute("""CREATE TABLE IF NOT EXISTS users (
            name TEXT PRIMARY KEY COLLATE NOCASE, salt TEXT NOT NULL, hash TEXT NOT NULL,
            admin INTEGER NOT NULL DEFAULT 0, dbfile TEXT NOT NULL DEFAULT '', created TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS sessions (
            tok TEXT PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE, created REAL NOT NULL, expires REAL NOT NULL)""")
        db.commit()
        _ready = True
    return db


# ---- login sessions: a random token in an HttpOnly cookie; only its SHA-256 is stored
def _th(tok):
    return hashlib.sha256(tok.encode()).hexdigest()


def new_session(name, days):
    tok = secrets.token_urlsafe(32)
    now = time.time()
    db = _db()
    db.execute("DELETE FROM sessions WHERE expires < ?", (now,))
    db.execute("INSERT INTO sessions VALUES (?,?,?,?)", (_th(tok), name, now, now + days * 86400))
    db.commit()
    db.close()
    return tok


def session_user(tok):
    db = _db()
    r = db.execute("SELECT s.name FROM sessions s JOIN users u ON u.name = s.name WHERE s.tok=? AND s.expires>?",
                   (_th(tok), time.time())).fetchone()
    db.close()
    return r["name"] if r else None


def end_session(tok):
    db = _db()
    db.execute("DELETE FROM sessions WHERE tok=?", (_th(tok),))
    db.commit()
    db.close()


def purge_sessions(name, keep_tok=None):
    db = _db()
    db.execute("DELETE FROM sessions WHERE name=? AND tok<>?", (name, _th(keep_tok) if keep_tok else ""))
    db.commit()
    db.close()


def _hash(pw, salt):
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), ITER).hex()


def count():
    db = _db()
    n = db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    db.close()
    return n


def get(name):
    db = _db()
    r = db.execute("SELECT * FROM users WHERE name=?", (name or "",)).fetchone()
    db.close()
    return dict(r) if r else None


def listing():
    db = _db()
    rows = [dict(r) for r in db.execute("SELECT name, admin, created FROM users ORDER BY name")]
    db.close()
    return rows


def add(name, pw, admin=False, min_len=8):
    name = (name or "").strip()
    if not NAME_RE.match(name):
        raise UserError("Username: 1 to 32 letters, digits, dot, dash or underscore")
    if len(pw or "") < min_len:
        raise UserError(f"Password must be at least {min_len} characters")
    db = _db()
    try:
        if db.execute("SELECT 1 FROM users WHERE name=?", (name,)).fetchone():
            raise UserError("That username already exists")
        first = db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
        salt = secrets.token_hex(16)
        # the first account adopts the existing single-user diary (fuel.db); everyone else gets a fresh file
        dbfile = "" if first else f"users/{name.lower()}.db"
        db.execute("INSERT INTO users VALUES (?,?,?,?,?,?)",
                   (name, salt, _hash(pw, salt), 1 if (admin or first) else 0, dbfile, time.strftime("%Y-%m-%d")))
        db.commit()
    finally:
        db.close()


def verify(name, pw):
    u = get(name)
    salt = u["salt"] if u else "00" * 16
    h = _hash(pw or "", salt)
    return u if u and hmac.compare_digest(h, u["hash"]) else None


def set_password(name, pw, min_len=8):
    if len(pw or "") < min_len:
        raise UserError(f"Password must be at least {min_len} characters")
    salt = secrets.token_hex(16)
    db = _db()
    n = db.execute("UPDATE users SET salt=?, hash=? WHERE name=?", (salt, _hash(pw, salt), name)).rowcount
    db.commit()
    db.close()
    if not n:
        raise UserError("No such user")


def delete(name):
    """Removes the login only; the diary file stays on disk so nothing is lost by accident."""
    db = _db()
    u = db.execute("SELECT * FROM users WHERE name=?", (name,)).fetchone()
    if not u:
        db.close()
        raise UserError("No such user")
    if u["admin"] and db.execute("SELECT COUNT(*) FROM users WHERE admin=1").fetchone()[0] <= 1:
        db.close()
        raise UserError("Cannot delete the last admin")
    db.execute("DELETE FROM users WHERE name=?", (name,))
    db.execute("DELETE FROM sessions WHERE name=?", (name,))
    db.commit()
    db.close()


def db_path(user, legacy_path):
    if not user or not user.get("dbfile"):
        return legacy_path
    return os.path.join(os.path.dirname(legacy_path), user["dbfile"])


def main(argv):
    usage = "usage: python -m app.users add NAME [--admin] | passwd NAME | del NAME | list"
    if len(argv) < 2:
        sys.exit(usage)
    cmd = argv[1]
    try:
        if cmd == "list":
            for u in listing():
                print(f"{u['name']:20} {'admin' if u['admin'] else 'user':6} {u['created']}")
        elif cmd in ("add", "passwd") and len(argv) >= 3:
            pw = os.environ.get("FUEL_NEW_PASSWORD")
            if not pw:
                pw = getpass.getpass("New password: ")
                if getpass.getpass("Again: ") != pw:
                    sys.exit("Passwords do not match, nothing changed")
            if cmd == "add":
                add(argv[2], pw, admin="--admin" in argv)
            else:
                set_password(argv[2], pw)
            print("ok")
        elif cmd == "del" and len(argv) >= 3:
            delete(argv[2])
            print("ok (diary file kept on disk)")
        else:
            sys.exit(usage)
    except UserError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main(sys.argv)
