import asyncio
import logging
import os
from pathlib import Path
import time
from typing import Any

from app.blink_service import BlinkService
from app.config_manager import ConfigManager
from app.mqtt_service import MqttService

_LOGGER = logging.getLogger(__name__)


class BridgeController:
    """Coordinates ConfigManager, BlinkService, MqttService, and background polling without global state."""

    def __init__(
        self,
        config_mgr: ConfigManager,
        blink_svc: BlinkService,
        mqtt_svc: MqttService | None = None,
        retry_delay: float = 10.0,
        idle_delay: float = 2.0,
    ):
        self.config_mgr = config_mgr
        self.blink_svc = blink_svc
        self.mqtt_svc = mqtt_svc or MqttService(
            on_arm=self.perform_arm,
            on_snap=self.trigger_snap,
            on_error=self.record_error,
        )
        self._retry_delay = retry_delay
        self._idle_delay = idle_delay

        self._state: dict[str, Any] = {
            "state": "STARTING",
            "mqtt_connected": False,
            "armed": False,
            "status_str": "Unknown",
            "cameras": [],
            "raw_json": "{}",
            "last_error": None,
            "error_id": 0,
            "updated_at": int(time.time()),
        }

        self._stop_event = asyncio.Event()
        self._wake_event = asyncio.Event()
        self._poll_task: asyncio.Task[None] | None = None

    def record_error(self, message: str) -> None:
        self._state["error_id"] = int(self._state["error_id"]) + 1
        self._state["last_error"] = message
        self._state["updated_at"] = int(time.time())

    def get_snapshot(self) -> dict[str, Any]:
        snapshot = dict(self._state)
        snapshot["mqtt_connected"] = self.mqtt_svc.connected
        return snapshot

    async def start(self) -> None:
        self._stop_event.clear()
        self._wake_event.clear()
        self.mqtt_svc.bind_loop(asyncio.get_running_loop())
        self.mqtt_svc.start(self.config_mgr.data)
        self._poll_task = asyncio.create_task(self._poll_loop(), name="blink-poll-loop")

    async def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        if self._poll_task is not None:
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                _LOGGER.error("Unexpected error while stopping poll loop: %s", exc)
            self._poll_task = None

        self.mqtt_svc.stop()
        await self.blink_svc.close()

    async def update_data(self) -> dict[str, Any]:
        try:
            await self.blink_svc.refresh()
            status = await self.blink_svc.get_status()
            self._state.update(
                {
                    "state": "CONNECTED",
                    "armed": status["armed"],
                    "status_str": status["status_str"],
                    "cameras": status["cameras"],
                    "raw_json": status["raw_json"],
                    "updated_at": int(time.time()),
                }
            )
            self.mqtt_svc.publish_state(status)
            return self.get_snapshot()
        except Exception as exc:
            msg = f"Failed to update Blink status: {exc}"
            _LOGGER.error("%s", msg)
            self._state["state"] = "ERROR"
            self.record_error(msg)
            raise

    async def perform_arm(self, arm: bool) -> dict[str, Any]:
        try:
            await self.blink_svc.arm_system(arm)
            return await self.update_data()
        except Exception as exc:
            msg = f"Failed to {'arm' if arm else 'disarm'} Blink system: {exc}"
            _LOGGER.error("%s", msg)
            self._state["state"] = "ERROR"
            self.record_error(msg)
            raise

    async def trigger_snap(self, target_id: str) -> str:
        try:
            image_url = await self.blink_svc.snap_picture(target_id)
            status = await self.blink_svc.get_status()
            self._state.update(
                {
                    "armed": status["armed"],
                    "status_str": status["status_str"],
                    "cameras": status["cameras"],
                    "raw_json": status["raw_json"],
                    "updated_at": int(time.time()),
                }
            )
            self.mqtt_svc.publish_state(status)
            return image_url
        except Exception as exc:
            msg = f"Snapshot failed for '{target_id}': {exc}"
            _LOGGER.error("%s", msg)
            self.record_error(msg)
            raise

    async def verify_2fa(self, code: str) -> dict[str, Any]:
        if not await self.blink_svc.validate_2fa(code):
            reason = self.blink_svc.last_error or "Invalid 2FA verification code"
            self._state["state"] = "WAITING_2FA"
            self.record_error(reason)
            raise ValueError(reason)

        self._state["state"] = "CONNECTED"
        self._wake_event.set()
        return await self.update_data()

    async def apply_config_updates(self, updates: dict[str, Any]) -> dict[str, Any]:
        public_cfg = self.config_mgr.update(updates)
        self.mqtt_svc.reconnect(self.config_mgr.data)
        self._state["state"] = "STARTING"
        self._wake_event.set()
        return public_cfg

    async def _wait_or_wake(self, timeout: float) -> None:
        if self._stop_event.is_set():
            return
        self._wake_event.clear()
        stop_wait = asyncio.create_task(self._stop_event.wait())
        wake_wait = asyncio.create_task(self._wake_event.wait())
        try:
            await asyncio.wait({stop_wait, wake_wait}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for pending in (stop_wait, wake_wait):
                if not pending.done():
                    pending.cancel()

    async def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            current_state = self._state["state"]
            if current_state == "WAITING_2FA":
                await self._wait_or_wake(self._idle_delay)
                continue

            if current_state != "CONNECTED":
                email = self.config_mgr.data.get("blink_email")
                password = self.config_mgr.data.get("blink_password")
                if not email or not password:
                    self._state["state"] = "CONFIG_REQUIRED"
                    await self._wait_or_wake(self._idle_delay)
                    continue

                login_res = await self.blink_svc.login(username=email, password=password)
                if login_res == "SUCCESS":
                    try:
                        await self.update_data()
                    except Exception:
                        await self._wait_or_wake(self._retry_delay)
                        continue
                elif login_res == "2FA_REQUIRED":
                    self._state["state"] = "WAITING_2FA"
                    await self._wait_or_wake(self._idle_delay)
                    continue
                elif login_res == "CONFIG_REQUIRED":
                    self._state["state"] = "CONFIG_REQUIRED"
                    await self._wait_or_wake(self._idle_delay)
                    continue
                else:
                    self._state["state"] = "ERROR"
                    self.record_error(self.blink_svc.last_error or "Blink authentication failed")
                    await self._wait_or_wake(self._retry_delay)
                    continue

            interval = float(self.config_mgr.data.get("poll_interval", 3600))
            await self._wait_or_wake(interval)

            if not self._stop_event.is_set() and self._state["state"] == "CONNECTED":
                try:
                    await self.update_data()
                except Exception:
                    await self._wait_or_wake(self._retry_delay)


def resolve_default_paths(
    data_dir: str | Path | None = None,
    config_path: str | Path | None = None,
) -> dict[str, Path]:
    """Resolves data, config, credentials, and image paths for Docker (`/config`) or local runs."""
    cfg_env = config_path or os.getenv("CONFIG_PATH")
    if data_dir is not None:
        base_dir = Path(data_dir)
    elif cfg_env:
        base_dir = Path(cfg_env).parent
    elif Path("/config").is_dir():
        base_dir = Path("/config")
    else:
        base_dir = Path("config")

    resolved_config = Path(cfg_env) if cfg_env else (base_dir / "blink_config.yaml")
    return {
        "data_dir": base_dir,
        "config_path": resolved_config,
        "creds_path": base_dir / "blink_credentials.json",
        "images_dir": base_dir / "images",
    }
