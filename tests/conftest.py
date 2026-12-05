import importlib.util
import json
import sys
import types
from typing import Any


def _install_blink_and_aiohttp_stubs_if_missing() -> None:
    """Provides lightweight test stubs when `aiohttp` or `blinkpy` are not installed on the host."""
    if importlib.util.find_spec("aiohttp") is None:
        aiohttp_mod = types.ModuleType("aiohttp")

        class DummyClientSession:
            def __init__(self, *args: Any, **kwargs: Any):
                self.closed = False

            async def close(self) -> None:
                self.closed = True

        aiohttp_mod.ClientSession = DummyClientSession  # type: ignore[attr-defined]
        sys.modules["aiohttp"] = aiohttp_mod

    if importlib.util.find_spec("blinkpy") is None:
        blinkpy_pkg = types.ModuleType("blinkpy")
        blinkpy_main = types.ModuleType("blinkpy.blinkpy")
        blinkpy_auth = types.ModuleType("blinkpy.auth")
        blinkpy_cam = types.ModuleType("blinkpy.camera")
        blinkpy_helpers = types.ModuleType("blinkpy.helpers")
        blinkpy_util = types.ModuleType("blinkpy.helpers.util")

        class BlinkTwoFARequiredError(Exception):
            pass

        class Auth:
            def __init__(self, login_data: dict[str, Any], session: Any = None, no_prompt: bool = True):
                self.data = dict(login_data)
                self.session = session
                self.no_prompt = no_prompt
                self.header = {"token-auth": "stub-token"}

        class Blink:
            def __init__(self, session: Any = None):
                self.session = session
                self.auth: Any = None
                self.urls: Any = None
                self.homescreen: dict[str, Any] | None = None
                self.cameras: dict[str, Any] = {}
                self.sync: dict[str, Any] = {}

            async def start(self) -> bool:
                return True

            async def save(self, filename: str) -> None:
                with open(filename, "w", encoding="utf-8") as handle:
                    json.dump(self.auth.data if self.auth else {}, handle)

            async def send_2fa_code(self, code: str) -> bool:
                return True

            async def refresh(self, force_cache: bool = False) -> None:
                return None

        class BlinkCamera:
            def __init__(self, sync: Any):
                self.sync = sync
                self.name: str | None = None
                self.camera_id: Any = None
                self.network_id: Any = None
                self.serial: str | None = None
                self.product_type: str | None = None
                self.attributes: dict[str, Any] = {}

            async def snap_picture(self) -> None:
                return None

        async def json_load(filename: str) -> dict[str, Any]:
            with open(filename, "r", encoding="utf-8") as handle:
                return json.load(handle)

        blinkpy_auth.BlinkTwoFARequiredError = BlinkTwoFARequiredError  # type: ignore[attr-defined]
        blinkpy_auth.Auth = Auth  # type: ignore[attr-defined]
        blinkpy_main.Blink = Blink  # type: ignore[attr-defined]
        blinkpy_cam.BlinkCamera = BlinkCamera  # type: ignore[attr-defined]
        blinkpy_util.json_load = json_load  # type: ignore[attr-defined]

        sys.modules["blinkpy"] = blinkpy_pkg
        sys.modules["blinkpy.blinkpy"] = blinkpy_main
        sys.modules["blinkpy.auth"] = blinkpy_auth
        sys.modules["blinkpy.camera"] = blinkpy_cam
        sys.modules["blinkpy.helpers"] = blinkpy_helpers
        sys.modules["blinkpy.helpers.util"] = blinkpy_util


_install_blink_and_aiohttp_stubs_if_missing()
