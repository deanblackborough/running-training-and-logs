"""The login's plain parts: hashing a password, signing a cookie, and slowing down guessing.

Nothing here touches the database or the web framework, so each part can be tested on its own.
`web/gate.py` puts them to work, and `auth_store.py` keeps the password.

One shared password guards the whole app. There are no users. The password is kept only as a
scrypt hash, and a browser that has logged in holds a cookie signed with a key that changes
whenever the password does.
"""

import base64
import binascii
import hashlib
import hmac
import re
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable

# A passphrase of this many characters (not bytes) is the shortest `set-password` accepts. The
# longest the login form will even try: it keeps a huge paste from costing more than a wrong guess.
MIN_PASSWORD_LENGTH = 16
MAX_PASSWORD_LENGTH = 1024

# scrypt, from Python's standard library, so there is no new package to keep up to date. These are
# the usual interactive-login settings: about 32 MiB of memory and a few tens of milliseconds. They
# are written into each stored hash, so raising them later still lets an old hash be checked.
SCRYPT_N = 2**15
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_LENGTH = 32
SALT_LENGTH = 16
# A stored hash that asks for more than this is not one of ours, and is not worth running.
SCRYPT_MAX_N = 2**20
SCRYPT_MAX_R = 32
SCRYPT_MAX_P = 4

SIGNING_KEY_LENGTH = 32

# How long a login lasts, and the cookie that carries it.
SESSION_DAYS = 30
SESSION_SECONDS = SESSION_DAYS * 24 * 3600
SESSION_COOKIE = "runlog_session"


def password_problem(password: str) -> str | None:
    """Why a new password is not allowed, in words, or None when it is fine."""
    if len(password) < MIN_PASSWORD_LENGTH:
        return (
            f"The password must be at least {MIN_PASSWORD_LENGTH} characters. "
            "Three or four unrelated words make a good one."
        )
    if len(password) > MAX_PASSWORD_LENGTH:
        return f"The password can be at most {MAX_PASSWORD_LENGTH} characters."
    return None


# ---------------------------------------------------------------- the password


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    # maxmem: OpenSSL's default cap is exactly what n=2**15, r=8 needs, so it has to be lifted.
    return hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=n,
        r=r,
        p=p,
        dklen=SCRYPT_LENGTH,
        maxmem=256 * n * r,
    )


def _encode(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def hash_password(password: str) -> str:
    """The password as it is kept: `scrypt$n$r$p$salt$hash`, with a fresh random salt."""
    salt = secrets.token_bytes(SALT_LENGTH)
    digest = _scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_encode(salt)}${_encode(digest)}"


def check_password(password: str, stored: str) -> bool:
    """Is this the password behind `stored`? False for anything that doesn't read as one of ours."""
    if not password or len(password) > MAX_PASSWORD_LENGTH:
        return False
    try:
        name, n_text, r_text, p_text, salt_text, digest_text = stored.split("$")
        n, r, p = int(n_text), int(r_text), int(p_text)
        salt = base64.b64decode(salt_text, validate=True)
        digest = base64.b64decode(digest_text, validate=True)
    except (ValueError, binascii.Error):
        return False
    if (
        name != "scrypt"
        or not 2 <= n <= SCRYPT_MAX_N
        or n & (n - 1)  # not a power of two
        or not 1 <= r <= SCRYPT_MAX_R
        or not 1 <= p <= SCRYPT_MAX_P
        or len(digest) != SCRYPT_LENGTH
    ):
        return False
    try:
        candidate = _scrypt(password, salt, n, r, p)
    except (ValueError, MemoryError):
        return False
    return hmac.compare_digest(candidate, digest)


def new_signing_key() -> bytes:
    return secrets.token_bytes(SIGNING_KEY_LENGTH)


# ---------------------------------------------------------------- the cookie

_SESSION_FORMAT = re.compile(r"(\d{1,12})\.([0-9a-f]{64})")


def _mac(key: bytes, expires: int) -> str:
    # The prefix says what is being signed, so this signature can never stand for anything else.
    return hmac.new(key, f"runlog-session-v1:{expires}".encode("ascii"), hashlib.sha256).hexdigest()


def sign_session(key: bytes, now: float | None = None) -> str:
    """A cookie value that is good for SESSION_DAYS: `expiry.signature`."""
    expires = int((time.time() if now is None else now) + SESSION_SECONDS)
    return f"{expires}.{_mac(key, expires)}"


def session_is_valid(key: bytes, value: str | None, now: float | None = None) -> bool:
    """Was this cookie value signed with `key`, and has it not run out?"""
    found = _SESSION_FORMAT.fullmatch(value or "")
    if found is None:
        return False
    expires = int(found.group(1))
    now = time.time() if now is None else now
    # A date further ahead than we ever hand out was not made by us, even with a good signature.
    if not now < expires <= now + SESSION_SECONDS + 60:
        return False
    return hmac.compare_digest(found.group(2), _mac(key, expires))


# ---------------------------------------------------------------- slowing down guessing


class Throttle:
    """Five tries in a minute, then a minute's pause for everyone.

    The count is for the whole app, not for each address: behind `tailscale serve` every request
    seems to come from the Docker gateway, so an address means nothing. The price is that someone
    guessing can also pause the owner for a minute. With one owner and a tailnet around it, that is
    an acceptable trade.

    A try is counted when it starts, not when it fails, so a burst of requests sent at once can't
    all slip in before the first one has been judged. A right password clears the count.
    """

    def __init__(
        self,
        limit: int = 5,
        window: float = 60.0,
        pause: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.limit, self.window, self.pause, self.clock = limit, window, pause, clock
        self._tries: deque[float] = deque()
        self._paused_until = 0.0
        self._lock = threading.Lock()

    def start_try(self) -> float:
        """0 when this try may go ahead (and is counted), else how many seconds to wait."""
        with self._lock:
            now = self.clock()
            if now < self._paused_until:
                return self._paused_until - now
            while self._tries and now - self._tries[0] >= self.window:
                self._tries.popleft()
            self._tries.append(now)
            if len(self._tries) >= self.limit:
                self._paused_until = now + self.pause
                self._tries.clear()
            return 0.0

    def clear(self) -> None:
        """The right password was given: forget the tries and any pause."""
        with self._lock:
            self._tries.clear()
            self._paused_until = 0.0
