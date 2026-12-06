import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from blinkpy.auth import BlinkTwoFARequiredError
import pytest

from app.blink_service import BlinkService, sanitize_camera_name


class _FakeHttpResponse:
    def __init__(self, status: int, body: bytes):
        self.status = status
        self._body = body

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def read(self) -> bytes:
        return self._body


@pytest.mark.asyncio
async def test_blink_login_and_2fa_flows(tmp_path: Path):
    creds_path = tmp_path / "creds.json"
    svc = BlinkService(creds_path, images_dir=tmp_path / "images")

    assert await svc.login() == "CONFIG_REQUIRED"
    assert await svc.validate_2fa("123456") is False

    with patch("app.blink_service.Blink") as mock_blink_cls:
        mock_blink = MagicMock()
        mock_blink.start = AsyncMock(side_effect=BlinkTwoFARequiredError("2FA needed"))
        mock_blink_cls.return_value = mock_blink

        await svc.close()
        svc.session = None
        assert await svc.login("user@example.com", "secretpass") == "2FA_REQUIRED"
        assert svc.blink.auth.data["username"] == "user@example.com"

        mock_blink.send_2fa_code = AsyncMock(return_value=False)
        assert await svc.validate_2fa("000000") is False
        assert "rejected" in (svc.last_error or "")

        mock_blink.send_2fa_code = AsyncMock(return_value=True)
        mock_blink.save = AsyncMock()
        assert await svc.validate_2fa("654321") is True
        mock_blink.save.assert_awaited_once_with(str(creds_path))

    await svc.close()


@pytest.mark.asyncio
async def test_blink_login_merges_existing_token_and_records_errors(tmp_path: Path):
    creds_path = tmp_path / "creds.json"
    creds_path.write_text(json.dumps({"token": "cached-tok"}), encoding="utf-8")
    svc = BlinkService(creds_path, images_dir=tmp_path / "images")

    with patch("app.blink_service.Blink") as mock_blink_cls:
        mock_blink = MagicMock()
        mock_blink.urls = None
        mock_blink.start = AsyncMock(return_value=True)
        mock_blink.save = AsyncMock()
        mock_blink_cls.return_value = mock_blink

        assert await svc.login("user@example.com", "secretpass") == "SUCCESS"
        assert svc.blink.auth.data["token"] == "cached-tok"

        mock_blink.start = AsyncMock(side_effect=RuntimeError("network unreachable"))
        await svc.close()
        svc.session = None
        assert await svc.login("user@example.com", "secretpass") == "FAILED"
        assert "network unreachable" in (svc.last_error or "")

    await svc.close()


@pytest.mark.asyncio
async def test_blink_status_thumbnails_arm_and_snap_by_name_or_id(tmp_path: Path):
    images_dir = tmp_path / "images"
    svc = BlinkService(tmp_path / "creds.json", images_dir=images_dir)
    svc.session = MagicMock()
    svc.session.closed = False
    svc.session.get = MagicMock(return_value=_FakeHttpResponse(200, b"JPEGDATA"))
    svc.session.close = AsyncMock()

    cam_obj = MagicMock()
    cam_obj.camera_id = 101
    cam_obj.name = "Front Door"
    cam_obj.attributes = {"temperature": 71.6, "temperature_c": 22.0}
    cam_obj.snap_picture = AsyncMock()

    sync_mod = MagicMock()
    sync_mod.async_arm = AsyncMock()

    mock_blink = MagicMock()
    mock_blink.auth = SimpleNamespace(header={"token-auth": "abc"})
    mock_blink.urls = SimpleNamespace(base_url="https://rest-u001.immedia-semi.com/")
    mock_blink.sync = {"Home": sync_mod}
    mock_blink.refresh = AsyncMock()
    mock_blink.cameras = {"Front Door": cam_obj}
    mock_blink.homescreen = {
        "networks": [{"id": 1, "armed": True}],
        "cameras": [
            {"id": 101, "name": "Front Door", "type": "catalina", "status": "online", "thumbnail": "/media/101"},
            {
                "id": 102,
                "name": "Garage",
                "type": "catalina",
                "status": "offline",
                "thumbnail": "/media/102",
                "signals": {"temp": 68},
            },
        ],
        "owls": [
            {"id": 201, "name": "Garage", "type": "owl", "status": "online", "thumbnail": "https://cdn.example/201.jpg"}
        ],
    }
    svc.blink = mock_blink

    await svc.arm_system(True)
    sync_mod.async_arm.assert_awaited_once_with(True)

    status = await svc.get_status()
    assert status["armed"] is True
    assert status["status_str"] == "Armed"
    assert len(status["cameras"]) == 3
    by_id = {c["id"]: c for c in status["cameras"]}
    assert by_id["101"]["temperature"] == 22.0
    assert by_id["102"]["temperature"] == 20.0
    assert by_id["102"]["online"] is False
    # Mini/chickadee/owl devices without temperature sensors report None instead of 0
    assert by_id["201"]["temperature"] is None
    # Duplicate "Garage" cameras are disambiguated by device type
    assert by_id["102"]["name"] == "Garage (catalina)"
    assert by_id["201"]["name"] == "Garage (owl)"

    # Snap by slug/name ("front_door") resolves camera 101 and saves thumbnail
    snap_path = await svc.snap_picture("front_door")
    assert snap_path == "/images/101.jpg"
    cam_obj.snap_picture.assert_awaited_once()
    assert (images_dir / "101.jpg").read_bytes() == b"JPEGDATA"
    # Offline camera thumbnail is also cached and resolvable
    assert (images_dir / "102.jpg").read_bytes() == b"JPEGDATA"
    assert svc.resolve_image_path("102.jpg") == (images_dir / "102.jpg").resolve()

    # Empty or failed thumbnail responses preserve previously cached offline snapshots
    svc.session.get = MagicMock(return_value=_FakeHttpResponse(200, b""))
    await svc.download_thumbnails()
    assert (images_dir / "102.jpg").read_bytes() == b"JPEGDATA"
    svc.session.get = MagicMock(return_value=_FakeHttpResponse(200, b"JPEGDATA"))

    # Fallback to BlinkCamera.thumbnail when homescreen entry lacks thumbnail
    cam_obj.thumbnail = "/media/101-fallback"
    mock_blink.homescreen["cameras"][0].pop("thumbnail")
    svc.session.get = MagicMock(return_value=_FakeHttpResponse(200, b"FALLBACKJPEG"))
    await svc.download_thumbnails()
    assert (images_dir / "101.jpg").read_bytes() == b"FALLBACKJPEG"

    # Resolve image by both numeric ID and camera name
    assert svc.resolve_image_path("101.jpg") == (images_dir / "101.jpg").resolve()
    assert svc.resolve_image_path("front_door.jpg") == (images_dir / "101.jpg").resolve()
    assert svc.resolve_image_path("nonexistent.jpg") is None

    # Snap for camera missing from blink.cameras reconstructs BlinkCamera from homescreen
    with patch("app.blink_service.BlinkCamera") as mock_cam_cls:
        reconstructed = MagicMock()
        reconstructed.snap_picture = AsyncMock()
        mock_cam_cls.return_value = reconstructed
        assert await svc.snap_picture("201") == "/images/201.jpg"
        reconstructed.snap_picture.assert_awaited_once()

    with pytest.raises(LookupError):
        await svc.snap_picture("unknown_cam")

    assert sanitize_camera_name("Front Door #1") == "front_door_1"
    await svc.close()
