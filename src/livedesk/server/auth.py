"""Authentication: password hashing, session tokens, login throttling (D-038).

* **Passwords:** scrypt (standard library), N=2^15, r=8, p=1 (32 MiB, about 0.1 s),
  with a 16-byte random salt. Comparison is constant-time. A login for an unknown
  user still runs one scrypt against a dummy hash, so response time does not reveal
  whether the username exists.
* **Session tokens:** 256-bit random, sent only in an ``HttpOnly; SameSite=Strict``
  cookie (``Secure`` unless explicitly disabled for local http). The database stores
  only the SHA-256 of the token.
* **Throttling:** after ``max_failures`` failed logins for a username, or from a
  client address, within ``window_s``, further attempts are refused (HTTP 429) until
  the window passes. The state is in memory, so it is per server process; see
  docs/SECURITY.md for running more than one instance.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from collections import OrderedDict

N, R, P, DKLEN = 2**15, 8, 1, 32
MIN_PASSWORD = 12
_MAXMEM = 64 * 1024 * 1024


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=N, r=R, p=P, dklen=DKLEN, maxmem=_MAXMEM)
    enc = base64.b64encode
    return f"scrypt${N}${R}${P}${enc(salt).decode()}${enc(dk).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt_b64, dk_b64 = stored.split("$")
        if algo != "scrypt":
            return False
        salt, expected = base64.b64decode(salt_b64), base64.b64decode(dk_b64)
        dk = hashlib.scrypt(password.encode(), salt=salt, n=int(n), r=int(r), p=int(p),
                            dklen=len(expected), maxmem=_MAXMEM)  # fmt: skip
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk, expected)


DUMMY_HASH = hash_password(secrets.token_urlsafe(16))  # equalises unknown-user timing


def check_password_policy(password: str) -> None:
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"password must be at least {MIN_PASSWORD} characters")
    if len(password) > 1024:
        raise ValueError("password too long")


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class LoginThrottle:
    """Failed-login counters per key (username, client address), bounded in memory."""

    def __init__(self, max_failures: int = 5, window_s: float = 900, max_keys: int = 10_000):
        self.max_failures = max_failures
        self.window_s = window_s
        self._max_keys = max_keys
        self._failures: OrderedDict[str, list[float]] = OrderedDict()

    def _recent(self, key: str, now: float) -> list[float]:
        times = [t for t in self._failures.get(key, []) if now - t < self.window_s]
        if times:
            self._failures[key] = times
        else:
            self._failures.pop(key, None)
        return times

    def blocked(self, *keys: str, now: float | None = None) -> bool:
        t = time.monotonic() if now is None else now
        return any(len(self._recent(k, t)) >= self.max_failures for k in keys)

    def fail(self, *keys: str, now: float | None = None) -> None:
        t = time.monotonic() if now is None else now
        for k in keys:
            self._failures.setdefault(k, []).append(t)
            self._failures.move_to_end(k)
        while len(self._failures) > self._max_keys:
            self._failures.popitem(last=False)

    def succeed(self, *keys: str) -> None:
        for k in keys:
            self._failures.pop(k, None)
