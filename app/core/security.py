import base64
import binascii

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class TokenCipher:
    """Encrypts OAuth tokens using AES-256-GCM; store the returned bytes, never plaintext."""

    def __init__(self, encoded_key: str):
        try:
            key = base64.urlsafe_b64decode(encoded_key.encode("ascii"))
        except (ValueError, UnicodeEncodeError, binascii.Error) as exc:
            raise ValueError("TOKEN_ENCRYPTION_KEY must be URL-safe base64") from exc
        if len(key) != 32:
            raise ValueError("TOKEN_ENCRYPTION_KEY must decode to exactly 32 bytes")
        self._cipher = AESGCM(key)

    def encrypt(self, token: str) -> bytes:
        import os

        nonce = os.urandom(12)
        return nonce + self._cipher.encrypt(nonce, token.encode("utf-8"), None)

    def decrypt(self, ciphertext: bytes) -> str:
        if len(ciphertext) < 29:
            raise ValueError("Invalid encrypted token")
        nonce, payload = ciphertext[:12], ciphertext[12:]
        return self._cipher.decrypt(nonce, payload, None).decode("utf-8")
