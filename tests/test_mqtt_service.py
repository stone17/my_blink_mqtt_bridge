import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.mqtt_service import MqttService


def _make_fake_paho_client():
    client = MagicMock()
    client.connect = MagicMock()
    client.loop_start = MagicMock()
    client.loop_stop = MagicMock()
    client.disconnect = MagicMock()
    client.subscribe = MagicMock()
    client.publish = MagicMock()
    client.username_pw_set = MagicMock()
    return client


@pytest.mark.asyncio
async def test_mqtt_connect_discovery_publish_and_commands():
    arm_calls: list[bool] = []
    snap_calls: list[str] = []
    errors: list[str] = []
    clients: list[MagicMock] = []

    async def on_arm(arm: bool) -> None:
        arm_calls.append(arm)

    async def on_snap(target: str) -> None:
        snap_calls.append(target)

    def factory():
        c = _make_fake_paho_client()
        clients.append(c)
        return c

    svc = MqttService(on_arm=on_arm, on_snap=on_snap, on_error=errors.append, client_factory=factory)
    svc.bind_loop(asyncio.get_running_loop())

    started = svc.start(
        {"mqtt_broker": "192.168.1.10", "mqtt_port": 1883, "mqtt_username": "mqttu", "mqtt_password": "secret"}
    )
    assert started is True
    first_client = clients[0]
    first_client.username_pw_set.assert_called_once_with("mqttu", "secret")
    first_client.connect.assert_called_once_with("192.168.1.10", 1883, 60)
    first_client.loop_start.assert_called_once()

    # Simulate paho-mqtt v2 ReasonCode object with .value == 0
    svc._on_connect(first_client, None, None, SimpleNamespace(value=0), None)
    assert svc.connected is True
    assert first_client.subscribe.call_count == 3
    published_topics = [c.args[0] for c in first_client.publish.call_args_list]
    assert "homeassistant/alarm_control_panel/blink_hub/config" in published_topics
    assert "homeassistant/switch/blink_hub_switch/config" in published_topics

    # Publish state (cameras without temperature sensor omit sensor topic)
    svc.publish_state(
        {
            "armed": True,
            "cameras": [
                {"name": "Front Door", "slug": "front_door", "temperature": 19.5},
                {"name": "Entrance", "slug": "entrance", "temperature": None},
            ],
        }
    )
    first_client.publish.assert_any_call("blink/state", "armed_away", retain=True)
    first_client.publish.assert_any_call("blink/sensor/front_door/temp", 19.5)
    published_after_state = [c.args[0] for c in first_client.publish.call_args_list]
    assert "blink/sensor/entrance/temp" not in published_after_state

    # Dispatch incoming MQTT messages
    svc._on_message(first_client, None, SimpleNamespace(topic="blink/command", payload=b"ARM_AWAY"))
    svc._on_message(first_client, None, SimpleNamespace(topic="blink/switch/set", payload=b"OFF"))
    svc._on_message(first_client, None, SimpleNamespace(topic="blink/camera/front_door/snap", payload=b"PRESS"))
    await asyncio.sleep(0.05)

    assert arm_calls == [True, False]
    assert snap_calls == ["front_door"]
    assert errors == []

    # Reconnect stops old loop cleanly and creates fresh client
    svc.reconnect({"mqtt_broker": "192.168.1.20", "mqtt_port": 1884})
    first_client.loop_stop.assert_called_once()
    first_client.disconnect.assert_called_once()
    assert len(clients) == 2
    clients[1].connect.assert_called_once_with("192.168.1.20", 1884, 60)
    svc.stop()


@pytest.mark.asyncio
async def test_mqtt_reports_async_and_message_errors_without_swallowing():
    errors: list[str] = []

    async def failing_arm(arm: bool) -> None:
        raise RuntimeError("Blink API timeout")

    async def failing_snap(target: str) -> None:
        raise LookupError(f"Unknown camera {target}")

    svc = MqttService(
        on_arm=failing_arm,
        on_snap=failing_snap,
        on_error=errors.append,
        client_factory=_make_fake_paho_client,
    )
    svc.bind_loop(asyncio.get_running_loop())

    # Empty camera segment in snap topic is caught and reported (not silently dropped!)
    svc._on_message(svc.client, None, SimpleNamespace(topic="blink/camera//snap", payload=b"PRESS"))
    assert any("Empty camera identifier" in err for err in errors)

    # Coroutine exceptions from background thread dispatch are captured and reported
    svc._on_message(svc.client, None, SimpleNamespace(topic="blink/command", payload=b"ARM"))
    svc._on_message(svc.client, None, SimpleNamespace(topic="blink/camera/patio/snap", payload=b"PRESS"))
    await asyncio.sleep(0.05)

    assert any("Blink API timeout" in err for err in errors)
    assert any("Unknown camera patio" in err for err in errors)
