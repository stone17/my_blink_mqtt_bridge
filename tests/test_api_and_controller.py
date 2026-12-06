from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from fastapi.testclient import TestClient

from app.blink_service import BlinkService
from app.config_manager import ConfigManager
from app.controller import BridgeController
from app.main import create_app


def _build_test_stack(tmp_path: Path):
    cfg = ConfigManager(tmp_path / "blink_config.yaml")
    cfg.update(
        {
            "mqtt_broker": "127.0.0.1",
            "mqtt_port": 1883,
            "blink_email": "user@example.com",
            "blink_password": "secret",
            "poll_interval": 60,
        }
    )

    images_dir = tmp_path / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    (images_dir / "101.jpg").write_bytes(b"FAKEJPEG")

    blink_svc = MagicMock(spec=BlinkService)
    blink_svc.last_error = None
    blink_svc.login = AsyncMock(return_value="SUCCESS")
    blink_svc.refresh = AsyncMock()
    blink_svc.close = AsyncMock()
    blink_svc.arm_system = AsyncMock(return_value=True)
    blink_svc.validate_2fa = AsyncMock(return_value=True)
    blink_svc.snap_picture = AsyncMock(return_value="/images/101.jpg")
    blink_svc.get_status = AsyncMock(
        return_value={
            "armed": False,
            "status_str": "Disarmed",
            "cameras": [
                {
                    "id": "101",
                    "name": "Front Door",
                    "slug": "front_door",
                    "serial": "SN101",
                    "temperature": 21,
                    "online": True,
                    "raw_json": '{"id": 101}',
                }
            ],
            "raw_json": '{"networks_raw": []}',
        }
    )
    blink_svc.resolve_image_path.side_effect = lambda name: (
        (images_dir / "101.jpg") if name in ("101.jpg", "front_door.jpg") else None
    )

    mqtt_svc = MagicMock()
    mqtt_svc.connected = True
    mqtt_svc.bind_loop = MagicMock()
    mqtt_svc.start = MagicMock(return_value=True)
    mqtt_svc.stop = MagicMock()
    mqtt_svc.reconnect = MagicMock(return_value=True)
    mqtt_svc.publish_state = MagicMock()

    controller = BridgeController(
        config_mgr=cfg,
        blink_svc=blink_svc,
        mqtt_svc=mqtt_svc,
        retry_delay=0.05,
        idle_delay=0.05,
    )
    app = create_app(controller=controller)
    return app, controller, blink_svc, mqtt_svc


def test_frontend_assets_and_api_end_to_end(tmp_path: Path):
    app, controller, blink_svc, mqtt_svc = _build_test_stack(tmp_path)

    with TestClient(app) as client:
        # Index HTML has viewport meta tag, external stylesheet/script, and no plaintext passwords
        html_resp = client.get("/")
        assert html_resp.status_code == 200
        assert 'name="viewport"' in html_resp.text
        assert "/static/css/styles.css" in html_resp.text
        assert "/static/js/app.js" in html_resp.text
        assert "secret" not in html_resp.text

        css_resp = client.get("/static/css/styles.css")
        assert css_resp.status_code == 200
        assert ".camera-offline-overlay" in css_resp.text
        assert ".camera-preview-img-offline" in css_resp.text

        js_resp = client.get("/static/js/app.js")
        assert js_resp.status_code == 200
        assert "camera-offline-overlay" in js_resp.text
        assert client.get("/static/js/toast.js").status_code == 200

        # Public config hides plaintext passwords
        cfg_resp = client.get("/api/config")
        assert cfg_resp.status_code == 200
        cfg_json = cfg_resp.json()
        assert cfg_json["has_blink_password"] is True
        assert "blink_password" not in cfg_json

        # Status endpoint reflects connected state & cameras
        status_resp = client.get("/api/status")
        assert status_resp.status_code == 200
        assert status_resp.json()["cameras"][0]["name"] == "Front Door"

        # Arm endpoint
        blink_svc.get_status.return_value["armed"] = True
        blink_svc.get_status.return_value["status_str"] = "Armed"
        arm_resp = client.post("/api/arm", json={"arm": True})
        assert arm_resp.status_code == 200
        assert arm_resp.json()["armed"] is True
        blink_svc.arm_system.assert_awaited_with(True)

        # Snap endpoint (success & 404 lookup failure)
        snap_resp = client.post("/api/snap/front_door")
        assert snap_resp.status_code == 200
        assert snap_resp.json()["image_url"] == "/images/101.jpg"

        blink_svc.snap_picture.side_effect = LookupError("Camera 'missing' not found")
        missing_snap = client.post("/api/snap/missing")
        assert missing_snap.status_code == 404
        assert "not found" in missing_snap.json()["detail"]

        # 2FA endpoint (valid and invalid)
        assert client.post("/api/verify_2fa", json={"code": "123456"}).status_code == 200
        blink_svc.validate_2fa.return_value = False
        blink_svc.last_error = "Blink rejected the 2FA verification code"
        bad_2fa = client.post("/api/verify_2fa", json={"code": "000000"})
        assert bad_2fa.status_code == 400
        assert "rejected" in bad_2fa.json()["detail"]

        # Save config updates MQTT connection
        save_resp = client.post(
            "/api/config",
            json={
                "mqtt_broker": "10.10.0.2",
                "mqtt_port": 1885,
                "mqtt_username": "bridge",
                "mqtt_password": "",
                "poll_interval": 180,
                "blink_email": "user@example.com",
                "blink_password": "",
            },
        )
        assert save_resp.status_code == 200
        assert save_resp.json()["config"]["mqtt_broker"] == "10.10.0.2"
        mqtt_svc.reconnect.assert_called_once()

        # Images served by ID and camera slug
        assert client.get("/images/101.jpg").content == b"FAKEJPEG"
        assert client.get("/images/front_door.jpg").content == b"FAKEJPEG"
        assert client.get("/images/unknown.jpg").status_code == 404

    # Lifespan exit stops MQTT and closes Blink session cleanly
    mqtt_svc.stop.assert_called_once()
    blink_svc.close.assert_awaited_once()
