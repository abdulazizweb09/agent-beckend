import base64
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.conf import settings


def _key() -> bytes:
    raw = settings.ENCRYPTION_KEY
    # Accept hex or base64 or raw string; normalize to 32 bytes
    try:
        b = bytes.fromhex(raw)
        if len(b) == 32:
            return b
    except ValueError:
        pass
    try:
        b = base64.b64decode(raw)
        if len(b) == 32:
            return b
    except Exception:
        pass
    return hashlib_sha256(raw.encode())


def hashlib_sha256(data):
    import hashlib
    return hashlib.sha256(data).digest()


def encrypt(plaintext: str) -> str:
    key = _key()
    aesgcm = AESGCM(key)
    nonce = os.urandom(12)
    ct = aesgcm.encrypt(nonce, plaintext.encode(), None)
    return base64.b64encode(nonce + ct).decode()


def decrypt(ciphertext: str) -> str:
    key = _key()
    aesgcm = AESGCM(key)
    raw = base64.b64decode(ciphertext.encode())
    nonce, ct = raw[:12], raw[12:]
    return aesgcm.decrypt(nonce, ct, None).decode()
