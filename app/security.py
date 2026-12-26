"""Accounts, sessions, login throttling and CSRF."""
import hashlib
import hmac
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
MIN_PASSWORD = 10

_hasher = PasswordHasher()  # Argon2id, defaults are above the OWASP minimum
_slots = threading.Semaphore(3)  # each hash uses 64 MB, so limit how many run at once
_dummy = _hasher.hash(secrets.token_hex(8))


class AuthError(Exception):
    """Dutch message for the user."""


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
    if len(password) > 200:
        raise AuthError("Het wachtwoord is te lang.")


def create_user(username, name, password, role, by, must_change=True) -> int:
    username, name = username.strip(), name.strip()
    if not (2 <= len(username) <= 40) or not username.replace("-", "").replace(".", "").replace("_", "").isalnum():
        raise AuthError("Kies een gebruikersnaam van 2 tot 40 letters, cijfers, punten of streepjes.")
    if not 1 <= len(name) <= 60:
        raise AuthError("Vul een naam in.")
    if role not in ("admin", "judge"):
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


def setup_open() -> bool:
    return bool(settings.setup_token) and not db.value("SELECT COUNT(*) FROM users")


def first_admin(token, username, name, password):
    if not setup_open() or not hmac.compare_digest(token.strip().encode(), settings.setup_token.encode()):
        raise AuthError("De installatiecode klopt niet.")
    with db.tx():
        if db.value("SELECT COUNT(*) FROM users"):
            raise AuthError("Er is al een beheerder.")
        return create_user(username, name, password, "admin", "installatie", must_change=False)


def set_password(user_id, password, by, must_change):
    check_new_password(password)
    hashed = hash_password(password)
    with db.tx() as c:
        c.execute("UPDATE users SET pw_hash=?, must_change=? WHERE id=?", (hashed, int(must_change), user_id))
        c.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        db.audit(by, "wachtwoord gewijzigd", field=db.value("SELECT username FROM users WHERE id=?", user_id))


def change_user(user_id, role, active, by):
    with db.tx() as c:
        user = c.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if user is None or role not in ("admin", "judge"):
            raise AuthError("Dit account bestaat niet.")
        others = c.execute("SELECT COUNT(*) FROM users WHERE role='admin' AND active=1 AND id!=?", (user_id,)).fetchone()[0]
        if not others and (role != "admin" or not active):
            raise AuthError("Er moet minstens één actieve beheerder overblijven.")
        c.execute("UPDATE users SET role=?, active=? WHERE id=?", (role, int(active), user_id))
        if not active or role != user["role"]:
            c.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        if not active:
            c.execute("UPDATE pair_days SET claimed_by=NULL, claimed_at=NULL WHERE claimed_by=?", (user_id,))
        db.audit(by, "account gewijzigd", field=user["username"], old=f"{user['role']}/{user['active']}", new=f"{role}/{int(active)}")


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


def login_slot(address: str):
    """Throttle for the setup page."""
    _throttle({"address": f"i:{address}"})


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
