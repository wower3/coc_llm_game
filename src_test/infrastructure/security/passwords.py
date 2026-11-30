"""Fixed-cost password hashing with a random salt and constant-time comparison."""

import hashlib
import hmac
import secrets


class ScryptPasswords:
    def _derive(self, password: str, salt: bytes) -> bytes:
        return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)

    def hash(self, password: str) -> str:
        if not isinstance(password, str) or not 12 <= len(password) <= 256:
            raise ValueError("password must contain 12 to 256 characters")
        salt = secrets.token_bytes(16)
        return "scrypt-v1$" + salt.hex() + "$" + self._derive(password, salt).hex()

    def verify(self, password: str, encoded: str) -> bool:
        if not isinstance(password, str) or not 1 <= len(password) <= 256:
            return False
        try:
            name, salt_hex, key_hex = encoded.split("$")
            salt, key = bytes.fromhex(salt_hex), bytes.fromhex(key_hex)
            if name != "scrypt-v1" or len(salt) != 16 or len(key) != 32:
                return False
        except (ValueError, TypeError):
            return False
        return hmac.compare_digest(self._derive(password, salt), key)
