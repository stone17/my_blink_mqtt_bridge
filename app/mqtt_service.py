import asyncio
from collections.abc import Awaitable, Callable
import json
import logging
from typing import Any

import paho.mqtt.client as mqtt_client

from app.blink_service import sanitize_camera_name

_LOGGER = logging.getLogger(__name__)

ArmCallback = Callable[[bool], Awaitable[None]]
SnapCallback = Callable[[str], Awaitable[None]]
ErrorCallback = Callable[[str], None]


class MqttService:
    """Manages MQTT connectivity, Home Assistant discovery, state publishing, and command dispatch."""

    def __init__(
        self,
        on_arm: ArmCallback,
        on_snap: SnapCallback,
        on_error: ErrorCallback | None = None,
        client_factory: Callable[[], mqtt_client.Client] | None = None,
    ):
        self._on_arm = on_arm
        self._on_snap = on_snap
        self._on_error = on_error
        self._client_factory = client_factory or self._default_client_factory
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_running = False
        self.connected = False
        self.client: mqtt_client.Client = self._build_client()

    @staticmethod
    def _default_client_factory() -> mqtt_client.Client:
        if hasattr(mqtt_client, "CallbackAPIVersion"):
            return mqtt_client.Client(mqtt_client.CallbackAPIVersion.VERSION2)
        return mqtt_client.Client()

    def _build_client(self) -> mqtt_client.Client:
        client = self._client_factory()
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_message = self._on_message
        return client

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def _report_error(self, message: str) -> None:
        _LOGGER.error("%s", message)
        if self._on_error:
            self._on_error(message)

    def start(self, config: dict[str, Any]) -> bool:
        broker = str(config.get("mqtt_broker", "")).strip()
        port = int(config.get("mqtt_port", 1883))
        if not broker:
            self._report_error("MQTT broker address is empty; skipping MQTT connect")
            return False

        try:
            user = str(config.get("mqtt_username", "")).strip()
            pwd = str(config.get("mqtt_password", ""))
            if user:
                self.client.username_pw_set(user, pwd or None)

            _LOGGER.info("Connecting to MQTT broker %s:%d", broker, port)
            self.client.connect(broker, port, 60)
            self.client.loop_start()
            self._loop_running = True
            return True
        except Exception as exc:
            self.connected = False
            self._report_error(f"MQTT connection failed ({broker}:{port}): {exc}")
            return False

    def stop(self) -> None:
        try:
            if self._loop_running:
                self.client.loop_stop()
                self._loop_running = False
            self.client.disconnect()
        except Exception as exc:
            _LOGGER.error("Error while stopping MQTT client: %s", exc)
        finally:
            self.connected = False

    def reconnect(self, config: dict[str, Any]) -> bool:
        self.stop()
        self.client = self._build_client()
        return self.start(config)

    def _on_connect(self, client: Any, userdata: Any, flags: Any, reason_code: Any, properties: Any = None) -> None:
        rc_value = getattr(reason_code, "value", reason_code)
        if rc_value == 0:
            self.connected = True
            _LOGGER.info("MQTT connected successfully")
            client.subscribe("blink/command")
            client.subscribe("blink/switch/set")
            client.subscribe("blink/camera/+/snap")
            self.publish_discovery()
        else:
            self.connected = False
            self._report_error(f"MQTT broker refused connection (code={reason_code})")

    def _on_disconnect(self, *args: Any, **kwargs: Any) -> None:
        self.connected = False

    def _schedule_coro(self, coro: Awaitable[None], description: str) -> None:
        if self._loop is None or self._loop.is_closed():
            coro_close = getattr(coro, "close", None)
            if callable(coro_close):
                coro_close()
            self._report_error(f"Cannot dispatch MQTT command ({description}): event loop unavailable")
            return

        future = asyncio.run_coroutine_threadsafe(coro, self._loop)

        def _handle_result(done_future: Any) -> None:
            try:
                exc = done_future.exception()
            except asyncio.CancelledError:
                return
            if exc is not None:
                self._report_error(f"MQTT command '{description}' failed: {exc}")

        future.add_done_callback(_handle_result)

    def _on_message(self, client: Any, userdata: Any, msg: Any) -> None:
        try:
            topic = str(msg.topic)
            raw_payload = msg.payload.decode("utf-8", errors="replace").strip()
            upper_payload = raw_payload.upper()

            if topic == "blink/command":
                if upper_payload in ("ARM", "ARM_AWAY"):
                    self._schedule_coro(self._on_arm(True), "arm")
                elif upper_payload == "DISARM":
                    self._schedule_coro(self._on_arm(False), "disarm")
                else:
                    _LOGGER.warning("Ignored unsupported payload '%s' on blink/command", raw_payload)
                return

            if topic == "blink/switch/set":
                if upper_payload == "ON":
                    self._schedule_coro(self._on_arm(True), "switch_on")
                elif upper_payload == "OFF":
                    self._schedule_coro(self._on_arm(False), "switch_off")
                else:
                    _LOGGER.warning("Ignored unsupported payload '%s' on blink/switch/set", raw_payload)
                return

            parts = topic.split("/")
            if len(parts) == 4 and parts[0] == "blink" and parts[1] == "camera" and parts[3] == "snap":
                target_camera = parts[2].strip()
                if not target_camera:
                    raise ValueError(f"Empty camera identifier in topic '{topic}'")
                self._schedule_coro(self._on_snap(target_camera), f"snap:{target_camera}")
        except Exception as exc:
            self._report_error(f"Error processing MQTT message on '{getattr(msg, 'topic', '?')}': {exc}")

    def _publish_discovery_entity(self, component: str, object_id: str, payload: dict[str, Any]) -> None:
        topic = f"homeassistant/{component}/{object_id}/config"
        self.client.publish(topic, json.dumps(payload), retain=True)

    def publish_discovery(self) -> None:
        device_info = {"identifiers": ["blink_hub"], "name": "Blink Hub", "manufacturer": "Blink"}

        self._publish_discovery_entity(
            "alarm_control_panel",
            "blink_hub",
            {
                "name": "Blink System",
                "unique_id": "blink_hub_main",
                "command_topic": "blink/command",
                "state_topic": "blink/state",
                "availability_topic": "blink/status",
                "payload_disarm": "DISARM",
                "payload_arm_away": "ARM_AWAY",
                "code_arm_required": False,
                "code_disarm_required": False,
                "device": device_info,
            },
        )

        self._publish_discovery_entity(
            "switch",
            "blink_hub_switch",
            {
                "name": "Blink Arm/Disarm",
                "unique_id": "blink_hub_switch",
                "command_topic": "blink/switch/set",
                "state_topic": "blink/switch/state",
                "availability_topic": "blink/status",
                "payload_on": "ON",
                "payload_off": "OFF",
                "icon": "mdi:security",
                "device": device_info,
            },
        )

    def publish_state(self, status_data: dict[str, Any]) -> None:
        try:
            armed = bool(status_data.get("armed", False))
            self.client.publish("blink/state", "armed_away" if armed else "disarmed", retain=True)
            self.client.publish("blink/switch/state", "ON" if armed else "OFF", retain=True)
            self.client.publish("blink/status", "online", retain=True)

            for cam in status_data.get("cameras", []):
                temp = cam.get("temperature")
                if temp is not None:
                    clean_name = cam.get("slug") or sanitize_camera_name(str(cam.get("name", "unknown")))
                    self.client.publish(f"blink/sensor/{clean_name}/temp", temp)
        except Exception as exc:
            self._report_error(f"Failed publishing MQTT state: {exc}")
