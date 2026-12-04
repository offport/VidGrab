"""Sign-in for the built-in web server (vidgrab/serve): password hashing, browser sessions and a login throttle.

Nothing here touches the disk. The password hash lives in Settings (kept in serve.bin, see ui/store.py; like every other
setting); the sessions a phone holds and the per-client failure counters live in memory and die with the app.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
import time
from dataclasses import dataclass

ALGO = "pbkdf2_sha256"
ITERATIONS = 600_000          # OWASP's 2023 figure for PBKDF2-HMAC-SHA256; ~0.2 s per check on a desktop
SESSION_TTL_S = 30 * 24 * 3600  # a phone stays signed in for 30 days of use
MAX_FAILS = 5                 # wrong passwords from one client before it has to wait
LOCK_S = 60                   # ... this long (doubling every further round of failures)
MIN_PASSWORD = 6


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def hash_password(password: str, iterations: int = ITERATIONS) -> str:
    """A salted PBKDF2-HMAC-SHA256 hash, self-describing: algo$iterations$salt$hash (all base64)."""
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"{ALGO}${iterations}${_b64(salt)}${_b64(dk)}"


def verify_password(password: str, stored: str) -> bool:
    """True when `password` matches a hash from hash_password(); False for anything malformed (never raises)."""
    try:
        algo, iters, salt_b64, dk_b64 = (stored or "").split("$")
        if algo != ALGO:
            return False
        salt, want = base64.b64decode(salt_b64), base64.b64decode(dk_b64)
        got = hashlib.pbkdf2_hmac("sha256", (password or "").encode("utf-8"), salt, int(iters))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, want)


def password_problem(password: str) -> str:
    """Why a new password is not acceptable ('' = fine). Short and plain, for the Settings dialog."""
    if len(password) < MIN_PASSWORD:
        return f"The password needs at least {MIN_PASSWORD} characters."
    return ""


@dataclass
class Session:
    token: str
    user: str
    ip: str
    created: float
    last_seen: float


class SessionStore:
    """Signed-in browsers: random tokens (the cookie value) -> who, from where, when. Memory only, thread-safe."""

    def __init__(self, ttl_s: float = SESSION_TTL_S):
        self.ttl_s = ttl_s
        self._lock = threading.Lock()
        self._by_token: dict[str, Session] = {}

    def issue(self, user: str, ip: str, now: float | None = None) -> str:
        now = time.time() if now is None else now
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._by_token[token] = Session(token, user, ip, now, now)
        return token

    def check(self, token: str | None, now: float | None = None) -> Session | None:
        """The live session for a cookie value (touching last_seen), or None when unknown or expired."""
        if not token:
            return None
        now = time.time() if now is None else now
        with self._lock:
            s = self._by_token.get(token)
            if s is None:
                return None
            if now - s.last_seen > self.ttl_s:
                del self._by_token[token]
                return None
            s.last_seen = now
            return s

    def revoke(self, token: str | None) -> None:
        with self._lock:
            self._by_token.pop(token or "", None)

    def clear(self) -> None:
        with self._lock:
            self._by_token.clear()

    def active(self, now: float | None = None) -> list[Session]:
        now = time.time() if now is None else now
        with self._lock:
            return [s for s in self._by_token.values() if now - s.last_seen <= self.ttl_s]


class LoginGuard:
    """Per-client brute-force brake: after MAX_FAILS wrong passwords a client waits LOCK_S, then twice that, ..."""

    def __init__(self, max_fails: int = MAX_FAILS, lock_s: float = LOCK_S):
        self.max_fails, self.lock_s = max_fails, lock_s
        self._lock = threading.Lock()
        self._fails: dict[str, int] = {}
        self._until: dict[str, float] = {}
        self._rounds: dict[str, int] = {}

    def wait_s(self, ip: str, now: float | None = None) -> float:
        """Seconds this client still has to wait before another attempt is accepted (0 = go ahead)."""
        now = time.time() if now is None else now
        with self._lock:
            return max(0.0, self._until.get(ip, 0.0) - now)

    def failed(self, ip: str, now: float | None = None) -> float:
        """Record a wrong password; returns the wait imposed (0 when attempts remain)."""
        now = time.time() if now is None else now
        with self._lock:
            n = self._fails.get(ip, 0) + 1
            if n >= self.max_fails:
                rounds = self._rounds.get(ip, 0)
                wait = self.lock_s * (2 ** rounds)
                self._rounds[ip] = rounds + 1
                self._fails[ip] = 0
                self._until[ip] = now + wait
                return wait
            self._fails[ip] = n
            return 0.0

    def succeeded(self, ip: str) -> None:
        with self._lock:
            self._fails.pop(ip, None)
            self._until.pop(ip, None)
            self._rounds.pop(ip, None)
