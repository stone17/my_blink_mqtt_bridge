import json
import logging
from pathlib import Path
from typing import Any

import aiohttp
from blinkpy.auth import Auth, BlinkTwoFARequiredError
from blinkpy.blinkpy import Blink
from blinkpy.camera import BlinkCamera
from blinkpy.helpers.util import json_load

_LOGGER = logging.getLogger(__name__)

DEVICE_CATEGORIES = ("owls", "cameras", "doorbells", "chickadees")
DEFAULT_BASE_URL = "https://rest-prod.immedia-semi.com"


def sanitize_camera_name(name: str) -> str:
    """Normalizes a camera display name into an MQTT/URL-safe slug."""
    cleaned = name.strip().lower().replace(" ", "_")
    return "".join(ch for ch in cleaned if ch.isalnum() or ch in ("_", "-"))


class BlinkService:
    """Encapsulates Blink cloud authentication, polling, snapshots, and thumbnail caching."""

    def __init__(self, creds_path: str | Path, images_dir: str | Path | None = None):
        self.creds_path = Path(creds_path)
        self.images_dir = Path(images_dir) if images_dir is not None else self.creds_path.parent / "images"
        self.session: aiohttp.ClientSession | None = None
        self.blink: Blink | None = None
        self.last_error: str | None = None

    def _ensure_images_dir(self) -> None:
        try:
            self.images_dir.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            _LOGGER.error("Could not create images directory %s: %s", self.images_dir, exc)
            raise

    async def start_session(self) -> None:
        if not self.session or self.session.closed:
            self.session = aiohttp.ClientSession()
            self.blink = Blink(session=self.session)

    async def login(self, username: str | None = None, password: str | None = None) -> str:
        self.last_error = None
        await self.start_session()

        auth_data: dict[str, Any] = {}
        if self.creds_path.exists():
            try:
                loaded = await json_load(str(self.creds_path))
                if isinstance(loaded, dict):
                    auth_data = loaded
            except Exception as exc:
                _LOGGER.warning("Failed to load existing Blink credentials from %s: %s", self.creds_path, exc)
                auth_data = {}

        if username:
            auth_data["username"] = username
        if password:
            auth_data["password"] = password

        if not auth_data.get("username") or not auth_data.get("password"):
            return "CONFIG_REQUIRED"

        assert self.blink is not None
        self.blink.auth = Auth(auth_data, session=self.session, no_prompt=True)

        try:
            await self.blink.start()
            self.creds_path.parent.mkdir(parents=True, exist_ok=True)
            await self.blink.save(str(self.creds_path))
            base_url = getattr(getattr(self.blink, "urls", None), "base_url", None)
            if base_url:
                _LOGGER.info("Authenticated with Blink API (%s)", base_url)
            return "SUCCESS"
        except BlinkTwoFARequiredError:
            _LOGGER.info("2FA verification code required for Blink login")
            return "2FA_REQUIRED"
        except Exception as exc:
            self.last_error = f"Blink login failed: {exc}"
            _LOGGER.error("%s", self.last_error)
            return "FAILED"

    async def validate_2fa(self, code: str) -> bool:
        self.last_error = None
        if not self.blink or not getattr(self.blink, "auth", None):
            self.last_error = "2FA validation failed: Blink session is not initialized"
            _LOGGER.error("%s", self.last_error)
            return False

        try:
            verified = await self.blink.send_2fa_code(code.strip())
            if verified:
                self.creds_path.parent.mkdir(parents=True, exist_ok=True)
                await self.blink.save(str(self.creds_path))
                _LOGGER.info("Blink 2FA verification succeeded; credentials saved")
                return True

            self.last_error = "Blink rejected the 2FA verification code"
            _LOGGER.warning("%s", self.last_error)
            return False
        except Exception as exc:
            self.last_error = f"2FA validation error: {exc}"
            _LOGGER.error("%s", self.last_error)
            return False

    async def arm_system(self, arm: bool = True) -> bool:
        if not self.blink:
            raise RuntimeError("Blink client is not initialized")

        action_label = "ARM" if arm else "DISARM"
        _LOGGER.info("Executing %s on Blink sync modules", action_label)
        try:
            sync_modules = getattr(self.blink, "sync", None) or {}
            for _, sync_module in sync_modules.items():
                await sync_module.async_arm(arm)

            await self.blink.refresh(force_cache=True)
            return True
        except Exception as exc:
            self.last_error = f"Failed to {action_label.lower()} Blink system: {exc}"
            _LOGGER.error("%s", self.last_error)
            raise

    async def refresh(self) -> None:
        if not self.blink:
            raise RuntimeError("Blink client is not initialized")

        try:
            await self.blink.refresh(force_cache=True)
            await self.download_thumbnails()
        except Exception as exc:
            self.last_error = f"Failed to refresh Blink data: {exc}"
            _LOGGER.error("%s", self.last_error)
            raise

    def _iter_raw_devices(self) -> list[dict[str, Any]]:
        """Consolidates all device dicts across Blink homescreen categories in one place."""
        if not self.blink:
            return []

        homescreen = getattr(self.blink, "homescreen", None)
        if not isinstance(homescreen, dict):
            return []

        devices: list[dict[str, Any]] = []
        for category in DEVICE_CATEGORIES:
            items = homescreen.get(category, [])
            if not isinstance(items, list):
                continue
            for item in items:
                if isinstance(item, dict):
                    item_copy = dict(item)
                    item_copy["category_type"] = category
                    devices.append(item_copy)
        return devices

    def _matches_identifier(self, target: str, cam_id: Any, name: str | None) -> bool:
        norm = target.strip().lower()
        if str(cam_id).lower() == norm:
            return True
        if name:
            if name.strip().lower() == norm or sanitize_camera_name(name) == sanitize_camera_name(norm):
                return True
        return False

    def _find_camera_object(self, target: str) -> Any | None:
        if not self.blink:
            return None
        cameras_map = getattr(self.blink, "cameras", None) or {}
        for map_key, cam_obj in cameras_map.items():
            cam_id = getattr(cam_obj, "camera_id", "")
            cam_name = getattr(cam_obj, "name", None) or str(map_key)
            if self._matches_identifier(target, cam_id, cam_name):
                return cam_obj
        return None

    def _resolve_thumbnail_url(self, thumb_url: str) -> str:
        if thumb_url.startswith("http"):
            return thumb_url
        base = getattr(getattr(self.blink, "urls", None), "base_url", None) or DEFAULT_BASE_URL
        return f"{base.rstrip('/')}/{thumb_url.lstrip('/')}"

    async def download_thumbnails(self) -> None:
        """Downloads thumbnails for all cameras found in Blink homescreen data."""
        if not self.blink or not self.session:
            return

        self._ensure_images_dir()
        headers = self.blink.auth.header if getattr(self.blink, "auth", None) else None

        for dev in self._iter_raw_devices():
            cam_id = str(dev.get("id", ""))
            name = str(dev.get("name", "Unknown"))
            thumb_url = dev.get("thumbnail")
            if not thumb_url and cam_id:
                cam_obj = self._find_camera_object(cam_id)
                thumb_url = getattr(cam_obj, "thumbnail", None) if cam_obj else None
            if not cam_id or not thumb_url:
                continue

            full_url = self._resolve_thumbnail_url(str(thumb_url))
            target_path = self.images_dir / f"{cam_id}.jpg"
            try:
                async with self.session.get(full_url, headers=headers) as resp:
                    if resp.status == 200:
                        data = await resp.read()
                        if data:
                            target_path.write_bytes(data)
                            _LOGGER.debug("Saved thumbnail for %s (%s, %d bytes)", name, target_path, len(data))
                    else:
                        _LOGGER.warning("Thumbnail fetch for %s returned HTTP %s", name, resp.status)
            except Exception as exc:
                _LOGGER.error("Error downloading thumbnail for %s: %s", name, exc)

    @staticmethod
    def _extract_temperature_celsius(dev: dict[str, Any], cam_obj: Any | None) -> float | int | None:
        """Returns camera temperature in Celsius, or None if the device lacks a temperature sensor."""
        attrs = getattr(cam_obj, "attributes", None) if cam_obj else None
        if isinstance(attrs, dict):
            if "temperature_c" in attrs:
                temp_c = attrs.get("temperature_c")
                if isinstance(temp_c, (int, float)) and not isinstance(temp_c, bool):
                    return temp_c
                return None
            raw_attr_temp = attrs.get("temperature")
            if isinstance(raw_attr_temp, (int, float)) and not isinstance(raw_attr_temp, bool):
                return raw_attr_temp

        signals = dev.get("signals")
        raw_signal_temp = signals.get("temp") if isinstance(signals, dict) else None
        if isinstance(raw_signal_temp, (int, float)) and not isinstance(raw_signal_temp, bool):
            return round((raw_signal_temp - 32) * 5.0 / 9.0, 1)

        return None

    async def get_status(self) -> dict[str, Any]:
        if not self.blink:
            return {"armed": False, "status_str": "Disconnected", "cameras": [], "raw_json": "{}"}

        homescreen = getattr(self.blink, "homescreen", None)
        networks = homescreen.get("networks", []) if isinstance(homescreen, dict) else []
        is_armed = any(
            isinstance(net, dict) and net.get("armed") is True
            for net in (networks if isinstance(networks, list) else [])
        )

        raw_devices = self._iter_raw_devices()
        name_counts: dict[str, int] = {}
        for dev in raw_devices:
            dev_name = str(dev.get("name", "Unknown"))
            name_counts[dev_name] = name_counts.get(dev_name, 0) + 1

        cameras: list[dict[str, Any]] = []
        for dev in raw_devices:
            original_name = str(dev.get("name", "Unknown"))
            cam_id = str(dev.get("id", ""))
            display_name = (
                f"{original_name} ({dev.get('type', 'cam')})"
                if name_counts.get(original_name, 0) > 1
                else original_name
            )
            online = dev.get("status") != "offline" if "status" in dev else True

            cam_obj = self._find_camera_object(cam_id)
            temp = self._extract_temperature_celsius(dev, cam_obj)

            cameras.append(
                {
                    "name": display_name,
                    "slug": sanitize_camera_name(display_name),
                    "id": cam_id,
                    "serial": dev.get("serial"),
                    "temperature": temp,
                    "online": online,
                    "raw_json": json.dumps(dev, indent=2, default=str),
                }
            )

        debug_data = {
            "networks_raw": networks if isinstance(homescreen, dict) else "No Data",
            "all_raw_devices": raw_devices,
        }

        return {
            "armed": is_armed,
            "status_str": "Armed" if is_armed else "Disarmed",
            "cameras": cameras,
            "raw_json": json.dumps(debug_data, indent=2, default=str),
        }

    async def snap_picture(self, target_identifier: str) -> str:
        """Triggers a snapshot by camera ID or camera name/slug and downloads refreshed thumbnails."""
        if not self.blink:
            raise RuntimeError("Blink client is not initialized")

        identifier = str(target_identifier).strip()
        target_cam = self._find_camera_object(identifier)
        resolved_id: str | None = str(getattr(target_cam, "camera_id", "")) if target_cam else None

        if not target_cam:
            raw_match = next(
                (
                    dev
                    for dev in self._iter_raw_devices()
                    if self._matches_identifier(identifier, dev.get("id", ""), dev.get("name"))
                ),
                None,
            )
            if not raw_match:
                raise LookupError(f"Camera '{identifier}' not found")

            resolved_id = str(raw_match.get("id"))
            _LOGGER.info("Reconstructing BlinkCamera instance for %s (id=%s)", raw_match.get("name"), resolved_id)
            target_cam = BlinkCamera(self.blink)
            target_cam.name = raw_match.get("name")
            target_cam.camera_id = raw_match.get("id")
            target_cam.network_id = raw_match.get("network_id")
            target_cam.serial = raw_match.get("serial")
            target_cam.product_type = raw_match.get("type")

        try:
            await target_cam.snap_picture()
            await self.blink.refresh(force_cache=True)
            await self.download_thumbnails()
            return f"/images/{resolved_id}.jpg"
        except Exception as exc:
            self.last_error = f"Snapshot failed for camera '{identifier}': {exc}"
            _LOGGER.error("%s", self.last_error)
            raise

    def resolve_image_path(self, name_or_id: str) -> Path | None:
        """Resolves `<id>.jpg` or `<camera_name>.jpg` to a cached file inside `images_dir`."""
        stem = Path(name_or_id).stem
        direct_candidate = (self.images_dir / f"{stem}.jpg").resolve()
        if direct_candidate.parent == self.images_dir.resolve() and direct_candidate.is_file():
            return direct_candidate

        for dev in self._iter_raw_devices():
            dev_id = str(dev.get("id", ""))
            dev_name = str(dev.get("name", ""))
            if dev_id and self._matches_identifier(stem, dev_id, dev_name):
                mapped = (self.images_dir / f"{dev_id}.jpg").resolve()
                if mapped.parent == self.images_dir.resolve() and mapped.is_file():
                    return mapped
        return None

    async def close(self) -> None:
        if self.session and not self.session.closed:
            try:
                await self.session.close()
            except Exception as exc:
                _LOGGER.error("Error closing aiohttp session: %s", exc)
