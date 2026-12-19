"""Door reed switch and MQTT events for doorbot.

Both parts are optional. A fault here never stops the lock:
`start()` returns an object whose methods never raise.

Environment:
  DOOR_SENSOR_PIN     BCM pin of the door switch. Unset = no sensor.
  DOOR_SENSOR_KIND    "handle" (default): the limit switch of the lock, pressed
                      when the handle is in the open position. The lock code
                      owns the pin setup. "reed": a reed switch, open = HIGH.
  MQTT_HOST           Broker host. Unset = no MQTT.
  MQTT_PORT           Broker port (1883).
  MQTT_USER           Broker user (doorbot).
  MQTT_PASSWORD_FILE  File with the broker password.
                      Default: $CREDENTIALS_DIRECTORY/mqtt-password.
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from datetime import datetime
from typing import Any, Callable, Mapping

STATE_TOPIC = "cclub/door/state"
UNLOCK_TOPIC = "cclub/door/unlock"
AVAIL_TOPIC = "cclub/door/availability"
HA_STATUS_TOPIC = "homeassistant/status"
SENSOR_CONFIG_TOPIC = "homeassistant/binary_sensor/doorbot/office_door/config"
EVENT_CONFIG_TOPIC = "homeassistant/event/doorbot/office_door_unlock/config"

POLL_INTERVAL = 0.05  # light on a Pi Zero
DEBOUNCE = 0.05

DEVICE = {"identifiers": ["doorbot"], "name": "doorbot"}
_AVAILABILITY = {
    "availability_topic": AVAIL_TOPIC,
    "payload_available": "online",
    "payload_not_available": "offline",
}


def log(message: str) -> None:
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{stamp}] {message}", flush=True)


def sensor_discovery() -> dict:
    """HA discovery for the door contact."""
    return {
        "name": "Office door",
        "unique_id": "cclub_office_door",
        "default_entity_id": "binary_sensor.office_door",
        "object_id": "office_door",
        "device_class": "door",
        "state_topic": STATE_TOPIC,
        "payload_on": "open",
        "payload_off": "closed",
        "qos": 1,
        "device": DEVICE,
        **_AVAILABILITY,
    }


def event_discovery() -> dict:
    """HA discovery for the unlock event."""
    return {
        "name": "Office door unlock",
        "unique_id": "cclub_door_unlock",
        "default_entity_id": "event.office_door_unlock",
        "object_id": "office_door_unlock",
        "event_types": ["unlock"],
        "state_topic": UNLOCK_TOPIC,
        "qos": 1,
        "device": DEVICE,
        **_AVAILABILITY,
    }


def unlock_payload(status: Mapping[str, Any], at: float) -> str:
    """Unlock event JSON from one Office-IoT poll."""
    return json.dumps(
        {
            "event_type": "unlock",
            "sender": status.get("sender") or None,
            "sound": status.get("sound") or None,
            "at": int(at),
        }
    )


class Debouncer:
    """Accept a level after it holds for `hold` seconds."""

    def __init__(self, hold: float = DEBOUNCE):
        self.hold = hold
        self.stable: bool | None = None
        self._raw: bool | None = None
        self._since = 0.0

    def update(self, raw: bool, now: float) -> bool | None:
        """Return the new stable level, or None."""
        if raw != self._raw:
            self._raw = raw
            self._since = now
        if raw != self.stable and now - self._since >= self.hold:
            self.stable = raw
            return raw
        return None


class DoorSensor:
    """Poll a door switch with a pull-up.

    handle: switch pressed (LOW) = handle turned = "open".
    reed: switch closed (LOW) = door closed.
    """

    def __init__(
        self,
        gpio: Any,
        pin: int,
        on_change: Callable[[str], None],
        kind: str = "handle",
        interval: float = POLL_INTERVAL,
        debounce: float = DEBOUNCE,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.gpio = gpio
        self.pin = pin
        self.kind = kind
        self.on_change = on_change
        self.interval = interval
        self.clock = clock
        self.debouncer = Debouncer(debounce)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def setup(self) -> None:
        # The lock code sets up its switch
        if self.kind == "reed":
            self.gpio.setup(self.pin, self.gpio.IN, pull_up_down=self.gpio.PUD_UP)

    def poll_once(self) -> None:
        low = self.gpio.input(self.pin) == self.gpio.LOW
        is_open = low if self.kind == "handle" else not low
        level = self.debouncer.update(is_open, self.clock())
        if level is not None:
            self.on_change("open" if level else "closed")

    def _run(self) -> None:
        errors = 0
        while not self._stop.wait(self.interval):
            try:
                self.poll_once()
                errors = 0
            except Exception as e:
                errors += 1
                if errors == 1:
                    log(f"Door sensor error: {e}")

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="door-sensor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1)


class MqttConfig:
    def __init__(self, host: str, port: int, user: str, password: str | None):
        self.host = host
        self.port = port
        self.user = user
        self.password = password

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> MqttConfig | None:
        """Read the config. None if MQTT_HOST is unset."""
        host = env.get("MQTT_HOST", "").strip()
        if not host:
            return None
        path = env.get("MQTT_PASSWORD_FILE", "").strip()
        if not path and env.get("CREDENTIALS_DIRECTORY"):
            path = os.path.join(env["CREDENTIALS_DIRECTORY"], "mqtt-password")
        password = None
        if path:
            with open(path) as f:
                password = f.read().strip()
        return cls(
            host=host,
            port=int(env.get("MQTT_PORT", "1883")),
            user=env.get("MQTT_USER", "doorbot").strip() or "doorbot",
            password=password,
        )


def make_client(mqtt: Any, client_id: str = "doorbot") -> Any:
    """Make a paho client on paho 1.x or 2.x."""
    api = getattr(mqtt, "CallbackAPIVersion", None)
    if api is not None:
        return mqtt.Client(api.VERSION2, client_id=client_id)
    return mqtt.Client(client_id=client_id)


class DoorMqtt:
    """Publish door state and unlock events. Never blocks."""

    def __init__(self, client: Any, config: MqttConfig, sensor: bool):
        self.client = client
        self.config = config
        self.sensor = sensor
        self.state: str | None = None
        client.on_connect = self._on_connect
        client.on_message = self._on_message

    def start(self) -> None:
        c = self.client
        c.will_set(AVAIL_TOPIC, "offline", qos=1, retain=True)
        if self.config.password is not None:
            c.username_pw_set(self.config.user, self.config.password)
        c.reconnect_delay_set(min_delay=1, max_delay=60)
        c.connect_async(self.config.host, self.config.port, keepalive=30)
        c.loop_start()

    def stop(self) -> None:
        try:
            info = self.client.publish(AVAIL_TOPIC, "offline", qos=1, retain=True)
            with contextlib.suppress(Exception):
                info.wait_for_publish(1)
            self.client.disconnect()
            self.client.loop_stop()
        except Exception as e:
            log(f"MQTT stop error: {e}")

    def _publish(self, topic: str, payload: str, retain: bool) -> None:
        try:
            self.client.publish(topic, payload, qos=1, retain=retain)
        except Exception as e:
            log(f"MQTT publish error: {e}")

    def _announce(self) -> None:
        self._publish(AVAIL_TOPIC, "online", True)
        if self.sensor:
            self._publish(SENSOR_CONFIG_TOPIC, json.dumps(sensor_discovery()), True)
        self._publish(EVENT_CONFIG_TOPIC, json.dumps(event_discovery()), True)
        if self.state is not None:
            self._publish(STATE_TOPIC, self.state, True)

    def _on_connect(self, client: Any, userdata: Any, flags: Any, rc: Any = 0, *args: Any) -> None:
        if rc != 0:
            log(f"MQTT connect refused: {rc}")
            return
        log("MQTT connected")
        try:
            client.subscribe(HA_STATUS_TOPIC, qos=1)
        except Exception as e:
            log(f"MQTT subscribe error: {e}")
        self._announce()

    def _on_message(self, client: Any, userdata: Any, msg: Any) -> None:
        if msg.topic == HA_STATUS_TOPIC and msg.payload == b"online":
            self._announce()

    def door(self, state: str) -> None:
        self.state = state
        self._publish(STATE_TOPIC, state, True)

    def unlock(self, status: Mapping[str, Any], at: float) -> None:
        self._publish(UNLOCK_TOPIC, unlock_payload(status, at), False)


class DoorEvents:
    """What doorbot_client calls. Methods never raise."""

    def __init__(self, sensor: DoorSensor | None = None, mqtt: DoorMqtt | None = None):
        self.sensor = sensor
        self.mqtt = mqtt

    def door(self, state: str) -> None:
        log(f"Door {state}")
        if self.mqtt is not None:
            self.mqtt.door(state)

    def unlock(self, status: Mapping[str, Any]) -> None:
        if self.mqtt is None:
            return
        try:
            self.mqtt.unlock(status, time.time())
        except Exception as e:
            log(f"Unlock event error: {e}")

    def stop(self) -> None:
        try:
            if self.sensor is not None:
                self.sensor.stop()
            if self.mqtt is not None:
                self.mqtt.stop()
        except Exception as e:
            log(f"Door events stop error: {e}")


def _load_mqtt(env: Mapping[str, str], sensor: bool, mqtt_module: Any) -> DoorMqtt | None:
    try:
        config = MqttConfig.from_env(env)
    except (OSError, ValueError) as e:
        log(f"MQTT off: bad config ({e})")
        return None
    if config is None:
        log("MQTT off: MQTT_HOST is not set")
        return None
    if mqtt_module is None:
        try:
            import paho.mqtt.client as mqtt_module
        except ImportError:
            log("MQTT off: install python3-paho-mqtt")
            return None
    return DoorMqtt(make_client(mqtt_module), config, sensor)


def start(
    gpio: Any,
    env: Mapping[str, str] | None = None,
    mqtt_module: Any = None,
) -> DoorEvents:
    """Start the sensor and MQTT from the environment."""
    env = os.environ if env is None else env
    events = DoorEvents()
    try:
        pin_text = env.get("DOOR_SENSOR_PIN", "").strip()
        pin = int(pin_text) if pin_text else None
    except ValueError:
        log(f"Door sensor off: bad DOOR_SENSOR_PIN {pin_text!r}")
        pin = None
    try:
        events.mqtt = _load_mqtt(env, pin is not None, mqtt_module)
        if events.mqtt is not None:
            events.mqtt.start()
    except Exception as e:
        log(f"MQTT off: {e}")
        events.mqtt = None
    if pin is None:
        return events
    kind = env.get("DOOR_SENSOR_KIND", "handle").strip() or "handle"
    if kind not in ("handle", "reed"):
        log(f"Door sensor off: bad DOOR_SENSOR_KIND {kind!r}")
        return events
    try:
        sensor = DoorSensor(gpio, pin, events.door, kind=kind)
        sensor.setup()
        sensor.start()
        events.sensor = sensor
        log(f"Door sensor ({kind}) on GPIO {pin}")
    except Exception as e:
        log(f"Door sensor off: {e}")
    return events
