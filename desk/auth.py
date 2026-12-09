"""Login for the public address. The laptop itself (127.0.0.1) needs no login; anything that arrives through a tunnel does.

One password for all your phones, made by `desk.py set-password` and shown once. Only a salted hash is stored (data/auth.json,
never in git). A correct password gives a 30-day cookie; wrong guesses are slowed and locked out."""
import hashlib
import hmac
import json
import secrets
import time

from . import core

FILE = core.DATA / "auth.json"
ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no look-alike characters
SESSION_DAYS = 30
PER_ADDRESS, ALL_ADDRESSES, LOCK_SECONDS = 5, 20, 900
_failures: dict[str, list[float]] = {}
_everyone: list[float] = []


def _normal(password: str) -> bytes:
    return "".join(c for c in password.lower() if c not in " -").encode()  # case, spaces and dashes do not matter; symbols do


def _hash(password: str, salt: bytes) -> str:
    return hashlib.pbkdf2_hmac("sha256", _normal(password), salt, 400_000).hex()


COMMON = {"password", "admin", "administrator", "welcome", "letmein", "qwerty", "iloveyou", "changeme", "marketdesk"}


def weak(password: str) -> str:
    """Why a chosen password is too easy to guess for a public address, or ''."""
    plain = _normal(password).decode()
    if len(plain) < 10:
        return "Too short: use at least 10 letters or digits (three words and a number works)."
    if any(word in plain for word in COMMON) or len(set(plain)) < 5:
        return "Too easy to guess: it contains a common word or repeats itself."
    return ""


def new_password() -> str:
    letters = "".join(secrets.choice(ALPHABET) for _ in range(16))
    return "-".join(letters[i:i + 4] for i in range(0, 16, 4))  # about 79 bits


def set_password(password: str) -> None:
    core.DATA.mkdir(parents=True, exist_ok=True)
    salt = secrets.token_bytes(16)
    FILE.write_text(json.dumps({"salt": salt.hex(), "hash": _hash(password, salt)}), encoding="utf-8")
    core.kv_set("sessions", {})  # a new password signs every phone out


def configured() -> bool:
    return FILE.exists()


def _recent(stamps: list[float], now: float) -> list[float]:
    stamps[:] = [t for t in stamps if now - t < LOCK_SECONDS]
    return stamps


def locked(address: str, now: float | None = None) -> bool:
    now = now or time.time()
    return len(_recent(_failures.setdefault(address, []), now)) >= PER_ADDRESS or len(_recent(_everyone, now)) >= ALL_ADDRESSES


def login(address: str, password: str, now: float | None = None) -> str | None:
    """A new session token if the password is right, else None. A wrong guess waits a second and counts."""
    now = now or time.time()
    if not configured() or locked(address, now):
        return None
    saved = json.loads(FILE.read_text(encoding="utf-8"))
    if hmac.compare_digest(_hash(password, bytes.fromhex(saved["salt"])), saved["hash"]):
        token = secrets.token_urlsafe(32)
        sessions = {k: v for k, v in core.kv_get("sessions", {}).items() if v > now}
        sessions[hashlib.sha256(token.encode()).hexdigest()] = now + SESSION_DAYS * 86400
        core.kv_set("sessions", sessions)
        return token
    _failures.setdefault(address, []).append(now)
    _everyone.append(now)
    time.sleep(1)
    return None


def valid(token: str, now: float | None = None) -> bool:
    now = now or time.time()
    if not token:
        return False
    return core.kv_get("sessions", {}).get(hashlib.sha256(token.encode()).hexdigest(), 0) > now


def logout(token: str) -> None:
    sessions = core.kv_get("sessions", {})
    sessions.pop(hashlib.sha256(token.encode()).hexdigest(), None)
    core.kv_set("sessions", sessions)
