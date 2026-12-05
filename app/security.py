import logging
from pathlib import Path
from cryptography.fernet import Fernet, InvalidToken

_LOGGER = logging.getLogger(__name__)


class SecretCipher:
    """Manages Fernet key persistence and password encryption/decryption without import-time I/O."""

    def __init__(self, key_path: Path):
        self._key_path = Path(key_path)
        self._fernet: Fernet | None = None

    @property
    def key_path(self) -> Path:
        return self._key_path

    def _ensure_fernet(self) -> Fernet | None:
        if self._fernet is not None:
            return self._fernet

        key = self._load_or_create_key()
        if not key:
            return None

        try:
            self._fernet = Fernet(key)
            return self._fernet
        except Exception as exc:
            _LOGGER.critical("Invalid Fernet key in %s: %s", self._key_path, exc)
            return None

    def _load_or_create_key(self) -> bytes | None:
        if self._key_path.exists():
            try:
                return self._key_path.read_bytes().strip()
            except Exception as exc:
                _LOGGER.critical("Failed to read encryption key from %s: %s", self._key_path, exc)
                return None

        try:
            self._key_path.parent.mkdir(parents=True, exist_ok=True)
            key = Fernet.generate_key()
            self._key_path.write_bytes(key)
            _LOGGER.info("Generated new encryption key at %s", self._key_path)
            return key
        except Exception as exc:
            _LOGGER.critical("Failed to generate encryption key at %s: %s", self._key_path, exc)
            return None

    def encrypt_password(self, password: str) -> str | None:
        """Encrypts a plaintext password string."""
        if not password:
            return None
        fernet = self._ensure_fernet()
        if not fernet:
            return None
        try:
            return fernet.encrypt(password.encode("utf-8")).decode("utf-8")
        except Exception as exc:
            _LOGGER.error("Password encryption failed: %s", exc)
            return None

    def decrypt_password(self, encrypted_password: str) -> str | None:
        """Decrypts an encrypted token; returns None and logs the error if invalid or plaintext."""
        if not encrypted_password:
            return None
        fernet = self._ensure_fernet()
        if not fernet:
            return None
        try:
            return fernet.decrypt(encrypted_password.encode("utf-8")).decode("utf-8")
        except InvalidToken as exc:
            _LOGGER.warning(
                "Password token is not valid Fernet ciphertext (treating as plaintext for migration): %s",
                exc,
            )
            return None
        except Exception as exc:
            _LOGGER.error("Password decryption error: %s", exc)
            return None
