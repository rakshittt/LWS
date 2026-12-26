"""AES-GCM helpers for BYOK provider secrets (shared with gateway via LWS_CREDENTIALS_KEY)."""

from __future__ import annotations

import os
from base64 import b64decode, b64encode
from hashlib import scrypt, sha256
from hmac import compare_digest

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def credentials_key() -> bytes:
    raw = os.environ.get("LWS_CREDENTIALS_KEY", "")
    if len(raw) == 64 and all(c in "0123456789abcdef" for c in raw.lower()):
        return bytes.fromhex(raw)
    if len(raw.encode()) >= 32:
        return sha256(raw.encode()).digest()
    raise ValueError("Set LWS_CREDENTIALS_KEY to a 32-byte hex key or a high-entropy secret")


def encrypt_secret(plaintext: str, key: bytes | None = None) -> bytes:
    key = key or credentials_key()
    nonce = os.urandom(12)
    packed = nonce + AESGCM(key).encrypt(nonce, plaintext.encode(), None)
    return packed


def decrypt_secret(blob: bytes, key: bytes | None = None) -> str:
    key = key or credentials_key()
    if len(blob) < 13:
        raise ValueError("invalid ciphertext")
    nonce, data = blob[:12], blob[12:]
    return AESGCM(key).decrypt(nonce, data, None).decode()


def password_hash(password: str, *, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    digest = scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${b64encode(salt).decode()}${b64encode(digest).decode()}"


def password_verify(password: str, encoded: str) -> bool:
    try:
        algo, salt_b64, digest_b64 = encoded.split("$", 2)
        if algo != "scrypt":
            return False
        salt = b64decode(salt_b64)
        expected = b64decode(digest_b64)
        got = scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
        return compare_digest(got, expected)
    except Exception:
        return False


def api_key_digest(secret: str) -> str:
    return sha256(secret.encode()).hexdigest()
