# Doorbot Client

This repository contains the client-side code and configuration for the Raspberry Pi Door Lock Controller.

## Components

- **`doorbot_client.py`**: The main Python script that polls the server and controls the hardware (stepper motor, relay, etc.).
- **`door_events.py`**: The optional door sensor and the MQTT events for Home Assistant. Install it next to `doorbot_client.py`.
- **`doorbot-client.service`**: Systemd service definition to ensure the bot starts on boot and restarts on failure.
- **`setup_doorbot.sh`**: A comprehensive setup script to provision a fresh Raspberry Pi with all necessary dependencies and configurations.
- **`sounds/`**: Directory containing WAV sound files used by the system (if applicable).

## Installation

### Quick Start (Fresh Pi)

1.  Clone this repository to your local machine or directly to the Pi.
2.  Run the setup script with sudo:

    ```bash
    sudo bash setup_doorbot.sh
    ```

### Manual Installation (Using this Repo)

If you have cloned this repository to `/home/doorbot/doorbot`, you can link the service file:

1.  Install dependencies: `sudo apt install python3 python3-pip python3-rpi.gpio python3-requests python3-paho-mqtt`
2.  Copy or link the service file:
    ```bash
    sudo cp doorbot-client.service /etc/systemd/system/
    sudo systemctl daemon-reload
    sudo systemctl enable doorbot-client
    sudo systemctl start doorbot-client
    ```

## Configuration

The main configuration (Server URL, GPIO pins) is currently located at the top of `doorbot_client.py`.

## Door sensor and Home Assistant

doorbot can read a door switch and send door events to Home Assistant (HA)
over MQTT. Both parts are optional. If you do not set the
variables below, doorbot only drives the lock. An MQTT fault never stops or delays
an unlock.

### The handle switch (default)

The lock already has a limit switch on BCM 7. The switch is pressed when the
handle is in the open position, by the motor or by a hand. Set
`DOOR_SENSOR_PIN=7` and `DOOR_SENSOR_KIND=handle`. No new wire is needed.
doorbot then reports "open" while the handle is turned and "closed" when the
handle comes back. The lock code keeps the setup of the pin.

### A reed switch (optional)

A reed switch shows if the door itself is open. Set `DOOR_SENSOR_KIND=reed`
and a free pin, for example BCM 23 (physical pin 16). Pins 4, 7, 15 and 18
are in use for the lock.

1. Connect one wire of the reed switch to BCM 23 (physical pin 16).
2. Connect the other wire to a ground pin, for example physical pin 14.
3. Put the magnet on the door and the switch on the frame. The two parts must
   touch or almost touch when the door is closed.

doorbot turns on the internal pull-up of the pin. Do not add a resistor. When
the door is closed, the switch is closed and the pin reads low. When the door
opens, or a wire breaks, the pin reads high and doorbot reports "open".

doorbot reads the pin each 50 ms. A new level must stay for 50 ms before
doorbot accepts it.

### Settings

Put these lines in `/home/doorbot/doorbot/.env`, or remove the `#` in front
of the `Environment=` lines in `doorbot-client.service`:

| Variable | Default | Meaning |
|---|---|---|
| `DOOR_SENSOR_PIN` | not set | BCM pin of the door switch: `7` for the handle switch. If not set, there is no sensor. |
| `DOOR_SENSOR_KIND` | `handle` | `handle`: the limit switch of the lock. `reed`: a reed switch on the door. |
| `MQTT_HOST` | not set | Address of the MQTT broker (the Mosquitto add-on of HA). If not set, there is no MQTT. |
| `MQTT_PORT` | `1883` | Port of the broker |
| `MQTT_USER` | `doorbot` | Broker user |
| `MQTT_PASSWORD_FILE` | `$CREDENTIALS_DIRECTORY/mqtt-password` | File with the broker password |

Do not put the password in `.env` or in the unit file.

### MQTT user and password

1. In HA, open Settings > People > Users. Add the user `doorbot` with a long
   random password. This user does not need administrator rights.
2. On the Pi, write the password to a file that only root can read:

   ```bash
   sudo install -d -m 700 /etc/doorbot
   sudo sh -c 'umask 077; cat > /etc/doorbot/mqtt-password'
   ```

   Type the password, push Enter, then push Ctrl-D.
3. In `doorbot-client.service`, remove the `#` in front of the
   `LoadCredential=` line. systemd then gives a copy of the file to the
   service in `$CREDENTIALS_DIRECTORY`. `LoadCredential` needs systemd 247 or
   later (Raspberry Pi OS 11 or later).
4. If systemd is older than 247, make the file readable by the service user:
   `sudo chown root:doorbot /etc/doorbot/mqtt-password`, then
   `sudo chmod 640 /etc/doorbot/mqtt-password`. Set
   `MQTT_PASSWORD_FILE=/etc/doorbot/mqtt-password` in `.env`, and do not use
   `LoadCredential`.
5. Run `sudo systemctl daemon-reload` and
   `sudo systemctl restart doorbot-client`.

### Topics

| Topic | Payload | Retained |
|---|---|---|
| `cclub/door/state` | `open` or `closed` | yes |
| `cclub/door/unlock` | `{"event_type": "unlock", "sender": "@nick:server" or null, "sound": ... or null, "at": <unix time>}` | no |
| `cclub/door/availability` | `online` or `offline` (last will) | yes |

doorbot sends the unlock event when an unlock starts. The `sender` value
comes from the `sender` key of the Office-IoT state. It is null if
Office-IoT does not send it.

### Entities in HA

HA MQTT discovery adds the device `doorbot` with these entities:

- `binary_sensor.office_door`: the door contact (device class `door`). It
  shows only when `DOOR_SENSOR_PIN` is set.
- `event.office_door_unlock`: one event for each unlock. The `sender` and
  `sound` values are attributes of the event.

doorbot sends the discovery data again when it connects and when HA starts
(`homeassistant/status` is `online`).

### Tests

The tests use a fake GPIO module and a fake MQTT client. They do not need a
Raspberry Pi.

```bash
uv run pytest
uv run ruff check && uv run ruff format --check
```

## Sounds

Sound files are located in the `sounds/` directory. Ensure your audio output is configured correctly on the Pi if sound playback is required.
