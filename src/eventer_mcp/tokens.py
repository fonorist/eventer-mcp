"""Bearer tokens: create them and hash them.

A token is the user's secret "key". We store only its SHA-256 hash, so a leaked
database doesn't leak working keys. The plain token is shown exactly once, when the
user is created.

Why SHA-256 and not bcrypt/argon2? Those are deliberately SLOW, to stop people
guessing weak human passwords. Our tokens are 256 random bits - nobody can guess
them - so a fast hash is enough, and fast matters because every request is checked.
"""

import hashlib
import secrets

TOKEN_PREFIX = "etk_"  # "eventer token": recognizable in configs and in secret scanners


def new_token() -> str:
    """A new random token like `etk_Vx3...` (32 random bytes, URL-safe text)."""
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """SHA-256 hex digest (64 chars). Same token -> same hash, so we can look it up."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
