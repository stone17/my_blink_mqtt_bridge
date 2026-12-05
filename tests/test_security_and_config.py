from pathlib import Path
import pytest
import yaml

from app.config_manager import ConfigManager
from app.security import SecretCipher


def test_secret_cipher_roundtrip_and_persistence(tmp_path: Path):
    key_file = tmp_path / "secrets.key"
    cipher = SecretCipher(key_file)
    assert not key_file.exists(), "SecretCipher should not create key file until needed"

    token = cipher.encrypt_password("super-secret")
    assert token is not None
    assert token != "super-secret"
    assert key_file.exists()

    reloaded_cipher = SecretCipher(key_file)
    assert reloaded_cipher.decrypt_password(token) == "super-secret"


def test_secret_cipher_handles_plaintext_and_invalid_key(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    cipher = SecretCipher(tmp_path / "secrets.key")
    assert cipher.encrypt_password("") is None
    assert cipher.decrypt_password("") is None
    assert cipher.decrypt_password("plain-password-from-manual-edit") is None

    bad_key_path = tmp_path / "corrupt.key"
    bad_key_path.write_bytes(b"not-a-valid-fernet-key")
    bad_cipher = SecretCipher(bad_key_path)
    assert bad_cipher.encrypt_password("secret") is None
    assert "Invalid Fernet key" in caplog.text


def test_config_manager_encrypts_passwords_and_masks_public_config(tmp_path: Path):
    cfg_path = tmp_path / "blink_config.yaml"
    mgr = ConfigManager(cfg_path)
    mgr.update(
        {
            "mqtt_broker": "10.0.0.5",
            "mqtt_port": 1884,
            "mqtt_username": "ha_user",
            "mqtt_password": "mqtt_secret_value",
            "blink_email": "user@example.com",
            "blink_password": "blink_secret_value",
            "poll_interval": 120,
        }
    )

    on_disk = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert on_disk["mqtt_password"] != "mqtt_secret_value"
    assert on_disk["blink_password"] != "blink_secret_value"

    public_cfg = mgr.get_public_config()
    assert "mqtt_password" not in public_cfg
    assert "blink_password" not in public_cfg
    assert public_cfg["has_mqtt_password"] is True
    assert public_cfg["has_blink_password"] is True
    assert public_cfg["mqtt_port"] == 1884

    # Leaving password fields blank on subsequent update must preserve existing passwords
    mgr.update({"mqtt_broker": "10.0.0.9", "mqtt_password": "", "blink_password": ""})
    reloaded = ConfigManager(cfg_path)
    assert reloaded.data["mqtt_broker"] == "10.0.0.9"
    assert reloaded.data["mqtt_password"] == "mqtt_secret_value"
    assert reloaded.data["blink_password"] == "blink_secret_value"

    # Explicit clear flag clears stored password
    reloaded.update({"clear_mqtt_password": True})
    assert reloaded.data["mqtt_password"] == ""
    assert reloaded.get_public_config()["has_mqtt_password"] is False


def test_config_manager_migrates_plaintext_passwords_and_validates(tmp_path: Path):
    cfg_path = tmp_path / "blink_config.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "mqtt_broker": "192.168.1.50",
                "mqtt_port": 1883,
                "mqtt_password": "legacy_plain_password",
                "poll_interval": 10,  # below minimum 60, should clamp on load
            }
        ),
        encoding="utf-8",
    )

    mgr = ConfigManager(cfg_path)
    assert mgr.data["mqtt_password"] == "legacy_plain_password"
    assert mgr.data["poll_interval"] == 60

    rewritten = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert rewritten["mqtt_password"] != "legacy_plain_password"

    with pytest.raises(ValueError, match="Polling interval"):
        mgr.update({"poll_interval": 30})

    with pytest.raises(ValueError, match="MQTT port"):
        mgr.update({"mqtt_port": 70000})
