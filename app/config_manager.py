import logging
import os
from pathlib import Path
from typing import Any
import yaml

from app.security import SecretCipher

_LOGGER = logging.getLogger(__name__)

PASSWORD_FIELDS = ("mqtt_password", "blink_password")
MIN_POLL_INTERVAL = 60


class ConfigManager:
    """Loads, validates, encrypts, and persists bridge settings in YAML format."""

    def __init__(self, filepath: str | Path, cipher: SecretCipher | None = None):
        self.filepath = Path(filepath)
        self._cipher = cipher or SecretCipher(self.filepath.parent / "secrets.key")
        self.data: dict[str, Any] = {
            "mqtt_broker": os.getenv("MQTT_BROKER", "192.168.0.100"),
            "mqtt_port": int(os.getenv("MQTT_PORT", "1883")),
            "mqtt_username": "",
            "mqtt_password": "",
            "poll_interval": 3600,
            "blink_email": "",
            "blink_password": "",
        }
        self.load()
        self.save()

    def load(self) -> dict[str, Any]:
        if not self.filepath.exists():
            return self.data

        try:
            with self.filepath.open("r", encoding="utf-8") as handle:
                raw_file = yaml.safe_load(handle)
            file_data = raw_file if isinstance(raw_file, dict) else {}

            for key in ("mqtt_broker", "mqtt_username", "blink_email"):
                if key in file_data and file_data[key] is not None:
                    self.data[key] = str(file_data[key]).strip()

            if "mqtt_port" in file_data and file_data["mqtt_port"] is not None:
                self.data["mqtt_port"] = int(file_data["mqtt_port"])

            if "poll_interval" in file_data and file_data["poll_interval"] is not None:
                self.data["poll_interval"] = max(MIN_POLL_INTERVAL, int(file_data["poll_interval"]))

            for pwd_field in PASSWORD_FIELDS:
                raw_val = file_data.get(pwd_field)
                if raw_val:
                    raw_str = str(raw_val)
                    decrypted = self._cipher.decrypt_password(raw_str)
                    self.data[pwd_field] = decrypted if decrypted is not None else raw_str
        except Exception as exc:
            _LOGGER.error("Failed to load configuration from %s: %s", self.filepath, exc)
            raise

        return self.data

    def save(self) -> None:
        try:
            self.filepath.parent.mkdir(parents=True, exist_ok=True)
            storage_data = dict(self.data)

            for pwd_field in PASSWORD_FIELDS:
                plain = storage_data.get(pwd_field)
                if plain:
                    encrypted = self._cipher.encrypt_password(str(plain))
                    if encrypted:
                        storage_data[pwd_field] = encrypted
                    else:
                        raise RuntimeError(f"Failed to encrypt '{pwd_field}'; refusing to write plaintext password")
                else:
                    storage_data[pwd_field] = ""

            with self.filepath.open("w", encoding="utf-8") as handle:
                yaml.safe_dump(storage_data, handle, default_flow_style=False, sort_keys=False)
        except Exception as exc:
            _LOGGER.error("Failed to save configuration to %s: %s", self.filepath, exc)
            raise

    def update(self, updates: dict[str, Any]) -> dict[str, Any]:
        """Updates configuration fields while preserving existing passwords when omitted or blank."""
        if "mqtt_broker" in updates and str(updates["mqtt_broker"]).strip():
            self.data["mqtt_broker"] = str(updates["mqtt_broker"]).strip()

        if "mqtt_port" in updates and updates["mqtt_port"] is not None:
            port = int(updates["mqtt_port"])
            if not (1 <= port <= 65535):
                raise ValueError("MQTT port must be between 1 and 65535")
            self.data["mqtt_port"] = port

        if "mqtt_username" in updates and updates["mqtt_username"] is not None:
            self.data["mqtt_username"] = str(updates["mqtt_username"]).strip()

        if "poll_interval" in updates and updates["poll_interval"] is not None:
            interval = int(updates["poll_interval"])
            if interval < MIN_POLL_INTERVAL:
                raise ValueError(f"Polling interval must be at least {MIN_POLL_INTERVAL} seconds")
            self.data["poll_interval"] = interval

        if "blink_email" in updates and updates["blink_email"] is not None:
            email = str(updates["blink_email"]).strip()
            if email:
                self.data["blink_email"] = email

        for pwd_field in PASSWORD_FIELDS:
            if updates.get(f"clear_{pwd_field}") is True:
                self.data[pwd_field] = ""
            elif updates.get(pwd_field):
                self.data[pwd_field] = str(updates[pwd_field])

        self.save()
        return self.get_public_config()

    def get_public_config(self) -> dict[str, Any]:
        """Returns sanitized configuration safe for browser exposure (no plaintext passwords)."""
        return {
            "mqtt_broker": self.data["mqtt_broker"],
            "mqtt_port": self.data["mqtt_port"],
            "mqtt_username": self.data["mqtt_username"],
            "has_mqtt_password": bool(self.data.get("mqtt_password")),
            "poll_interval": self.data["poll_interval"],
            "blink_email": self.data["blink_email"],
            "has_blink_password": bool(self.data.get("blink_password")),
        }
