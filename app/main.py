from contextlib import asynccontextmanager
import logging
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.blink_service import BlinkService
from app.config_manager import ConfigManager
from app.controller import BridgeController, resolve_default_paths

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
_LOGGER = logging.getLogger(__name__)

APP_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = APP_DIR / "templates"
STATIC_DIR = APP_DIR / "static"


class ArmRequest(BaseModel):
    arm: bool


class Verify2FARequest(BaseModel):
    code: str = Field(..., min_length=1)


class ConfigUpdateRequest(BaseModel):
    mqtt_broker: str = Field(..., min_length=1)
    mqtt_port: int = Field(default=1883, ge=1, le=65535)
    mqtt_username: str = ""
    mqtt_password: str = ""
    poll_interval: int = Field(default=3600, ge=60)
    blink_email: str = ""
    blink_password: str = ""
    clear_mqtt_password: bool = False
    clear_blink_password: bool = False


def _build_default_controller(
    data_dir: str | Path | None = None,
    config_path: str | Path | None = None,
) -> BridgeController:
    paths = resolve_default_paths(data_dir=data_dir, config_path=config_path)
    config_mgr = ConfigManager(paths["config_path"])
    blink_svc = BlinkService(creds_path=paths["creds_path"], images_dir=paths["images_dir"])
    return BridgeController(config_mgr=config_mgr, blink_svc=blink_svc)


def _get_controller(request: Request) -> BridgeController:
    ctrl: BridgeController | None = getattr(request.app.state, "controller", None)
    if ctrl is None:
        raise HTTPException(status_code=503, detail="Bridge controller is not initialized")
    return ctrl


def create_app(
    controller: BridgeController | None = None,
    data_dir: str | Path | None = None,
    config_path: str | Path | None = None,
) -> FastAPI:
    """Creates a FastAPI application instance with scoped dependencies and no import-time I/O."""

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        active_controller = controller or _build_default_controller(data_dir=data_dir, config_path=config_path)
        app_instance.state.controller = active_controller
        await active_controller.start()
        try:
            yield
        finally:
            await active_controller.stop()

    fastapi_app = FastAPI(title="Blink MQTT Bridge", lifespan=lifespan)
    fastapi_app.state.controller = controller
    fastapi_app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @fastapi_app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(TEMPLATES_DIR / "index.html")

    @fastapi_app.get("/api/status")
    async def api_status(request: Request) -> dict[str, Any]:
        return _get_controller(request).get_snapshot()

    @fastapi_app.get("/api/config")
    async def api_get_config(request: Request) -> dict[str, Any]:
        return _get_controller(request).config_mgr.get_public_config()

    @fastapi_app.post("/api/config")
    async def api_save_config(payload: ConfigUpdateRequest, request: Request) -> dict[str, Any]:
        ctrl = _get_controller(request)
        try:
            saved = await ctrl.apply_config_updates(payload.model_dump())
            return {"config": saved, "status": ctrl.get_snapshot()}
        except ValueError as exc:
            _LOGGER.warning("Invalid configuration update: %s", exc)
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            _LOGGER.error("Failed to apply configuration update: %s", exc)
            raise HTTPException(status_code=500, detail=f"Failed to save configuration: {exc}") from exc

    @fastapi_app.post("/api/arm")
    async def api_arm(payload: ArmRequest, request: Request) -> dict[str, Any]:
        ctrl = _get_controller(request)
        try:
            return await ctrl.perform_arm(payload.arm)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @fastapi_app.post("/api/snap/{target_id}")
    async def api_snap(target_id: str, request: Request) -> dict[str, Any]:
        ctrl = _get_controller(request)
        try:
            image_url = await ctrl.trigger_snap(target_id)
            return {"image_url": image_url, "status": ctrl.get_snapshot()}
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @fastapi_app.post("/api/verify_2fa")
    async def api_verify_2fa(payload: Verify2FARequest, request: Request) -> dict[str, Any]:
        ctrl = _get_controller(request)
        try:
            return await ctrl.verify_2fa(payload.code)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @fastapi_app.get("/images/{image_name}")
    async def get_camera_image(image_name: str, request: Request) -> FileResponse:
        ctrl = _get_controller(request)
        resolved = ctrl.blink_svc.resolve_image_path(image_name)
        if not resolved:
            raise HTTPException(status_code=404, detail=f"Snapshot '{image_name}' not found")
        return FileResponse(resolved, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    return fastapi_app


app = create_app()
