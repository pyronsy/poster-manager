"""Password hashing and temporary passwords. Standard library only."""
import hashlib
import hmac
import secrets

_ROUNDS = 200_000
_TEMP_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no look-alike characters (0/o, 1/l/i)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _ROUNDS)
    return f"pbkdf2${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt_hex, digest_hex = stored.split("$")
        salt = bytes.fromhex(salt_hex)
    except ValueError:
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _ROUNDS)
    return hmac.compare_digest(digest.hex(), digest_hex)


def password_problem(password: str):
    """Return a message if the password is too weak, otherwise None."""
    if len(password) < 8:
        return "Passwords need at least 8 characters."
    return None


def new_temp_password() -> str:
    return "".join(secrets.choice(_TEMP_ALPHABET) for _ in range(8))
