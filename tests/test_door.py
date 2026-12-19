import json

import door_events as de


class FakeGPIO:
    IN, HIGH, LOW, PUD_UP = "in", 1, 0, "up"

    def __init__(self, level=1):
        self.level = level
        self.setups = []

    def setup(self, pin, mode, pull_up_down=None):
        self.setups.append((pin, mode, pull_up_down))

    def input(self, pin):
        return self.level


class FakeInfo:
    def wait_for_publish(self, timeout=None):
        pass


class FakeClient:
    def __init__(self, fail=False):
        self.fail = fail
        self.published = []
        self.calls = []
        self.subscribed = []

    def publish(self, topic, payload, qos=0, retain=False):
        if self.fail:
            raise OSError("broker down")
        self.published.append((topic, payload, qos, retain))
        return FakeInfo()

    def subscribe(self, topic, qos=0):
        self.subscribed.append(topic)

    def __getattr__(self, name):
        if name in (
            "will_set",
            "username_pw_set",
            "reconnect_delay_set",
            "connect_async",
            "loop_start",
            "loop_stop",
            "disconnect",
        ):
            return lambda *a, **k: self.calls.append((name, a, k))
        raise AttributeError(name)


class FakeMqttModule:
    def __init__(self):
        self.client = FakeClient()

    def Client(self, *args, **kwargs):  # noqa: N802
        return self.client


class Msg:
    def __init__(self, topic, payload):
        self.topic = topic
        self.payload = payload


def topics(client):
    return [p[0] for p in client.published]


def test_debouncer_needs_a_stable_level():
    d = de.Debouncer(0.05)
    assert d.update(True, 0.00) is None
    assert d.update(False, 0.02) is None  # bounce
    assert d.update(True, 0.04) is None
    assert d.update(True, 0.08) is None
    assert d.update(True, 0.10) is True
    assert d.update(True, 0.20) is None


def test_handle_switch_pressed_means_open():
    # Lock limit switch: pressed = LOW
    gpio, seen, now = FakeGPIO(level=1), [], [0.0]
    sensor = de.DoorSensor(gpio, 7, seen.append, clock=lambda: now[0])
    sensor.setup()
    assert gpio.setups == []  # the lock code owns pin 7
    for level, want in (
        (1, ["closed"]),
        (0, ["closed", "open"]),
        (1, ["closed", "open", "closed"]),
    ):
        gpio.level = level
        for _ in range(4):
            sensor.poll_once()
            now[0] += 0.02
        assert seen == want


def test_bad_kind_turns_the_sensor_off():
    events = de.start(FakeGPIO(), env={"DOOR_SENSOR_PIN": "7", "DOOR_SENSOR_KIND": "x"})
    assert events.sensor is None


def test_sensor_reports_first_level_then_changes():
    gpio, seen, now = FakeGPIO(level=0), [], [0.0]
    sensor = de.DoorSensor(gpio, 23, seen.append, kind="reed", clock=lambda: now[0])
    sensor.setup()
    assert gpio.setups == [(23, "in", "up")]
    for _ in range(4):
        sensor.poll_once()
        now[0] += 0.02
    assert seen == ["closed"]
    gpio.level = 1
    for _ in range(4):
        sensor.poll_once()
        now[0] += 0.02
    assert seen == ["closed", "open"]


def test_no_env_means_today_behavior():
    events = de.start(FakeGPIO(), env={})
    assert events.sensor is None
    assert events.mqtt is None
    events.unlock({"letmein": True})
    events.stop()


def test_bad_pin_turns_the_sensor_off():
    events = de.start(FakeGPIO(), env={"DOOR_SENSOR_PIN": "abc"})
    assert events.sensor is None


def test_password_comes_from_the_file(tmp_path):
    secret = tmp_path / "pw"
    secret.write_text("s3cret\n")
    config = de.MqttConfig.from_env({"MQTT_HOST": "ha", "MQTT_PASSWORD_FILE": str(secret)})
    assert (config.host, config.port, config.user, config.password) == (
        "ha",
        1883,
        "doorbot",
        "s3cret",
    )
    (tmp_path / "mqtt-password").write_text("x")
    cred = de.MqttConfig.from_env({"MQTT_HOST": "ha", "CREDENTIALS_DIRECTORY": str(tmp_path)})
    assert cred.password == "x"


def test_missing_password_file_turns_mqtt_off(tmp_path):
    env = {"MQTT_HOST": "ha", "MQTT_PASSWORD_FILE": str(tmp_path / "none")}
    events = de.start(FakeGPIO(), env=env, mqtt_module=FakeMqttModule())
    assert events.mqtt is None


def test_start_connects_without_blocking(tmp_path):
    (tmp_path / "pw").write_text("pw")
    module = FakeMqttModule()
    env = {"MQTT_HOST": "ha", "MQTT_PASSWORD_FILE": str(tmp_path / "pw"), "DOOR_SENSOR_PIN": "23"}
    events = de.start(FakeGPIO(), env=env, mqtt_module=module)
    names = [c[0] for c in module.client.calls]
    assert names == [
        "will_set",
        "username_pw_set",
        "reconnect_delay_set",
        "connect_async",
        "loop_start",
    ]
    assert module.client.calls[0][1] == (de.AVAIL_TOPIC, "offline")
    assert module.client.calls[0][2] == {"qos": 1, "retain": True}
    assert events.sensor is not None
    events.stop()


def test_connect_publishes_discovery_and_state():
    client = FakeClient()
    mqtt = de.DoorMqtt(client, de.MqttConfig("ha", 1883, "doorbot", "pw"), sensor=True)
    mqtt.door("closed")
    client.published.clear()
    mqtt._on_connect(client, None, {}, 0)
    assert client.subscribed == [de.HA_STATUS_TOPIC]
    assert topics(client) == [
        de.AVAIL_TOPIC,
        de.SENSOR_CONFIG_TOPIC,
        de.EVENT_CONFIG_TOPIC,
        de.STATE_TOPIC,
    ]
    assert all(p[2] == 1 and p[3] for p in client.published)
    sensor = json.loads(client.published[1][1])
    assert sensor["unique_id"] == "cclub_office_door"
    assert sensor["default_entity_id"] == "binary_sensor.office_door"
    assert (sensor["payload_on"], sensor["payload_off"]) == ("open", "closed")
    assert sensor["device"] == {"identifiers": ["doorbot"], "name": "doorbot"}
    event = json.loads(client.published[2][1])
    assert event["event_types"] == ["unlock"]
    assert event["default_entity_id"] == "event.office_door_unlock"
    assert client.published[3][1] == "closed"


def test_paho2_connect_signature_and_refusal():
    client = FakeClient()
    mqtt = de.DoorMqtt(client, de.MqttConfig("ha", 1883, "doorbot", None), sensor=False)
    mqtt._on_connect(client, None, {}, 5, None)
    assert client.published == []
    mqtt._on_connect(client, None, {}, 0, None)
    assert de.SENSOR_CONFIG_TOPIC not in topics(client)
    assert de.EVENT_CONFIG_TOPIC in topics(client)


def test_ha_restart_republishes():
    client = FakeClient()
    mqtt = de.DoorMqtt(client, de.MqttConfig("ha", 1883, "doorbot", None), sensor=True)
    mqtt._on_message(client, None, Msg(de.HA_STATUS_TOPIC, b"offline"))
    assert client.published == []
    mqtt._on_message(client, None, Msg(de.HA_STATUS_TOPIC, b"online"))
    assert de.SENSOR_CONFIG_TOPIC in topics(client)


def test_unlock_event_has_sender_and_is_not_retained():
    client = FakeClient()
    events = de.DoorEvents(mqtt=de.DoorMqtt(client, de.MqttConfig("ha", 1, "d", None), True))
    events.unlock({"letmein": True, "sender": "@alice:x", "sound": ""})
    topic, payload, qos, retain = client.published[0]
    assert (topic, qos, retain) == (de.UNLOCK_TOPIC, 1, False)
    body = json.loads(payload)
    assert body["event_type"] == "unlock"
    assert body["sender"] == "@alice:x"
    assert body["sound"] is None
    assert isinstance(body["at"], int)
    events.unlock({"letmein": True})
    assert json.loads(client.published[1][1])["sender"] is None


def test_mqtt_errors_never_raise():
    client = FakeClient(fail=True)
    events = de.DoorEvents(mqtt=de.DoorMqtt(client, de.MqttConfig("ha", 1, "d", None), True))
    events.unlock({"letmein": True, "sender": "@a:x"})
    events.door("open")
    events.stop()


def test_missing_paho_keeps_running(monkeypatch):
    import builtins

    real = builtins.__import__

    def no_paho(name, *args, **kwargs):
        if name.startswith("paho"):
            raise ImportError(name)
        return real(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_paho)
    events = de.start(FakeGPIO(), env={"MQTT_HOST": "ha"})
    assert events.mqtt is None


def test_make_client_handles_both_paho_versions():
    class V2:
        class CallbackAPIVersion:
            VERSION2 = "v2"

        @staticmethod
        def Client(*args, **kwargs):  # noqa: N802
            return args, kwargs

    class V1:
        @staticmethod
        def Client(*args, **kwargs):  # noqa: N802
            return args, kwargs

    assert de.make_client(V2) == (("v2",), {"client_id": "doorbot"})
    assert de.make_client(V1) == ((), {"client_id": "doorbot"})
