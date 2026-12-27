"""Accounts, sessions, login throttling and CSRF."""
import hashlib
import ipaddress
import secrets
import threading
import time

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from . import db
from .settings import settings

IDLE = 12 * 3600
ABSOLUTE = 36 * 3600
WINDOW = 15 * 60
LIMITS = {"account": 5, "address": 30, "name": 200}
MIN_PASSWORD, MAX_PASSWORD = 10, 200

ROLES = {"superadmin": "Superbeheerder", "admin": "Beheerder", "judge": "Jurylid"}
ADMINS = ("superadmin", "admin")  # may open /admin
MANAGES = {"superadmin": ("admin", "judge"), "admin": ("judge",)}  # accounts each role may add and change

_hasher = PasswordHasher()  # Argon2id, defaults are above the OWASP minimum
_slots = threading.Semaphore(3)  # each hash uses 64 MB, so limit how many run at once
_dummy = _hasher.hash(secrets.token_hex(8))


class AuthError(Exception):
    """Dutch message for the user."""


class ConfigError(Exception):
    """A wrong value in .env. English message for the container log."""


def cookie_name() -> str:
    return "__Host-blogboek" if settings.cookie_secure else "blogboek"


def hash_password(password: str) -> str:
    with _slots:
        return _hasher.hash(password)


def _verify(stored: str, password: str) -> bool:
    with _slots:
        try:
            return _hasher.verify(stored, password)
        except (VerificationError, InvalidHashError):
            return False


def check_new_password(password: str):
    if len(password) < MIN_PASSWORD:
        raise AuthError(f"Kies een wachtwoord van minstens {MIN_PASSWORD} tekens.")
    if len(password) > MAX_PASSWORD:
        raise AuthError("Het wachtwoord is te lang.")


def _good_username(username) -> bool:
    # a-z only: login() lowercases the name, but SQLite ignores case for these letters alone
    return 2 <= len(username) <= 40 and username.isascii() and username.replace("-", "").replace(".", "").replace("_", "").isalnum()


def create_user(username, name, password, role, by, must_change=True) -> int:
    username, name = username.strip(), name.strip()
    if not _good_username(username):
        raise AuthError("Kies een gebruikersnaam van 2 tot 40 letters (a-z, zonder accenten), cijfers, punten of streepjes.")
    if not 1 <= len(name) <= 60:
        raise AuthError("Vul een naam in.")
    if role not in ("admin", "judge"):  # the superadmin comes from .env only
        raise AuthError("Kies een rol.")
    check_new_password(password)
    hashed = hash_password(password)
    with db.tx() as c:
        if c.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            raise AuthError("Deze gebruikersnaam bestaat al.")
        user_id = c.execute("INSERT INTO users(username,name,pw_hash,role,must_change,created_at) VALUES(?,?,?,?,?,?)",
                            (username, name, hashed, role, int(must_change), db.now())).lastrowid
        db.audit(by, "account gemaakt", field=username, new=role)
    return user_id


def sync_superadmin():
    """Give the one superadmin the name and password from .env.

    Runs at every start, after a waiting backup is restored, so .env always wins over the database.
    """
    username, password = settings.superadmin_username, settings.superadmin_password
    if not _good_username(username):
        raise ConfigError("set SUPERADMIN_USERNAME in .env: 2 to 40 letters (a-z), digits, dots, dashes or underscores")
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise ConfigError(f"set SUPERADMIN_PASSWORD in .env: {MIN_PASSWORD} to {MAX_PASSWORD} characters")
    with db.tx() as c:
        for old in c.execute("SELECT id, username FROM users WHERE role='superadmin' AND username!=?", (username,)).fetchall():
            c.execute("UPDATE users SET role='judge', active=0 WHERE id=?", (old["id"],))
            _end_access(c, old["id"])
            db.audit("systeem", "account gewijzigd", field=old["username"], old="superadmin", new="judge/0")
        user = c.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if user and user["role"] == "superadmin" and user["active"] and _verify(user["pw_hash"], password):
            return
        hashed = hash_password(password)
        if user:
            c.execute("UPDATE users SET pw_hash=?, role='superadmin', active=1, must_change=0 WHERE id=?", (hashed, user["id"]))
            c.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],))
        else:
            c.execute("INSERT INTO users(username,name,pw_hash,role,created_at) VALUES(?,?,?,'superadmin',?)",
                      (username, ROLES["superadmin"], hashed, db.now()))
        db.audit("systeem", "superbeheerder ingesteld uit .env", field=username)


def _end_access(c, user_id):
    c.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
    c.execute("UPDATE pair_days SET claimed_by=NULL, claimed_at=NULL WHERE claimed_by=?", (user_id,))


def set_password(user_id, password, by, must_change):
    check_new_password(password)
    hashed = hash_password(password)
    with db.tx() as c:
        c.execute("UPDATE users SET pw_hash=?, must_change=? WHERE id=?", (hashed, int(must_change), user_id))
        c.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        db.audit(by, "wachtwoord gewijzigd", field=db.value("SELECT username FROM users WHERE id=?", user_id))


def may_manage(actor: dict, role) -> bool:
    """Reads the actor again: it can be blocked or changed while its request is still open."""
    current = db.value("SELECT role FROM users WHERE id=? AND active=1", actor["id"])
    return role in MANAGES.get(current, ())


def _managed(c, user_id, actor):
    """The account, if `actor` may change it. Call this inside the transaction that makes the change."""
    user = c.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if user is None:
        raise AuthError("Dit account bestaat niet.")
    if not may_manage(actor, user["role"]):
        raise AuthError("Je mag dit account niet wijzigen.")
    return user


def reset_password(user_id, password, actor: dict) -> str:
    """Set a temporary password for someone else. Returns the username."""
    with db.tx() as c:
        user = _managed(c, user_id, actor)
        set_password(user_id, password, actor["username"], must_change=True)
    return user["username"]


def change_user(user_id, role, active, actor: dict):
    with db.tx() as c:
        user = _managed(c, user_id, actor)
        if not may_manage(actor, role):
            raise AuthError("Je mag deze rol niet geven.")
        c.execute("UPDATE users SET role=?, active=? WHERE id=?", (role, int(active), user_id))
        if not active:
            _end_access(c, user_id)
        elif role != user["role"]:
            c.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        db.audit(actor["username"], "account gewijzigd", field=user["username"], old=f"{user['role']}/{user['active']}", new=f"{role}/{int(active)}")


def client_address(peer: str, forwarded: str) -> str:
    """Address of the visitor. X-Forwarded-For counts only when it comes from the reverse proxy."""
    try:
        source = ipaddress.ip_address(peer)
    except ValueError:
        return peer or "onbekend"
    if forwarded and any(source.version == n.version and source in n for n in settings.trusted_proxies):
        last = forwarded.split(",")[-1].strip()  # the entry our own proxy added
        try:
            return str(ipaddress.ip_address(last))
        except ValueError:
            pass
    return peer


def _throttle(keys: dict) -> float:
    """Count an attempt before checking it, so parallel guesses cannot slip past the limit."""
    moment = time.time()
    with db.tx() as c:
        c.execute("DELETE FROM login_failures WHERE ts<?", (moment - WINDOW,))
        for kind, key in keys.items():
            if c.execute("SELECT COUNT(*) FROM login_failures WHERE key=?", (key,)).fetchone()[0] >= LIMITS[kind]:
                raise AuthError("Te veel mislukte pogingen. Probeer het over 15 minuten opnieuw.")
        c.executemany("INSERT INTO login_failures VALUES(?,?)", [(key, moment) for key in keys.values()])
    return moment


def _forget(keys: dict, moment: float):
    with db.tx() as c:
        c.executemany("DELETE FROM login_failures WHERE key=? AND ts=?", [(key, moment) for key in keys.values()])
        if "account" in keys:
            c.execute("DELETE FROM login_failures WHERE key=?", (keys["account"],))


def login(username: str, password: str, address: str) -> str:
    """Returns a new session token. Failures are throttled per account, address and name."""
    name = username.strip().lower()[:60]
    keys = {"account": f"a:{name}:{address}", "address": f"i:{address}", "name": f"n:{name}"}
    moment = _throttle(keys)
    user = db.row("SELECT * FROM users WHERE username=?", name)
    good = _verify(user["pw_hash"] if user else _dummy, password[:200])
    if not good or not user or not user["active"]:
        raise AuthError("Gebruikersnaam of wachtwoord klopt niet.")
    _forget(keys, moment)
    with db.tx() as c:
        c.execute("DELETE FROM sessions WHERE created<? OR seen<?", (moment - ABSOLUTE, moment - IDLE))
    return start_session(user["id"])


def check_current(user: dict, password: str, address: str):
    """Ask for the password again before a sensitive action."""
    keys = {"account": f"a:{user['username'].lower()}:{address}"}
    moment = _throttle(keys)
    if not _verify(db.value("SELECT pw_hash FROM users WHERE id=?", user["id"]), password[:200]):
        raise AuthError("Je huidige wachtwoord klopt niet.")
    _forget(keys, moment)


def start_session(user_id) -> str:
    token, moment = secrets.token_urlsafe(32), time.time()
    with db.tx() as c:
        c.execute("INSERT INTO sessions(token_hash,user_id,csrf,created,seen) VALUES(?,?,?,?,?)",
                  (_digest(token), user_id, secrets.token_urlsafe(24), moment, moment))
    return token


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def session_user(token: str | None) -> dict | None:
    if not token:
        return None
    moment = time.time()
    found = db.row("SELECT s.token_hash, s.csrf, s.seen, s.flash, u.id, u.username, u.name, u.role, u.must_change FROM sessions s "
                   "JOIN users u ON u.id=s.user_id WHERE s.token_hash=? AND u.active=1 AND s.created>? AND s.seen>?",
                   _digest(token), moment - ABSOLUTE, moment - IDLE)
    if found is None:
        return None
    if moment - found["seen"] > 300:
        with db.tx() as c:
            c.execute("UPDATE sessions SET seen=? WHERE token_hash=?", (moment, found["token_hash"]))
    return dict(found)


def logout(token):
    with db.tx() as c:
        c.execute("DELETE FROM sessions WHERE token_hash=?", (_digest(token or ""),))


def set_flash(user, message, kind="goed"):
    with db.tx() as c:
        c.execute("UPDATE sessions SET flash=? WHERE token_hash=?", (f"{kind}|{message}", user["token_hash"]))


def take_flash(user):
    if not user or not user.get("flash"):
        return None
    with db.tx() as c:
        c.execute("UPDATE sessions SET flash=NULL WHERE token_hash=?", (user["token_hash"],))
    kind, message = user["flash"].split("|", 1)
    return {"kind": kind, "message": message}
