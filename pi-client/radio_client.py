#!/usr/bin/env python3
import json, os, socket, subprocess, time, logging
import paho.mqtt.client as mqtt

BROKER = os.getenv("MQTT_HOST", "192.168.1.25")
PORT = int(os.getenv("MQTT_PORT", "1883"))
CLIENT_ID = os.getenv("RADIO_CLIENT_ID", socket.gethostname())
USERNAME = os.getenv("MQTT_USERNAME", "")
PASSWORD = os.getenv("MQTT_PASSWORD", "")
ALSA_DEVICE = os.getenv("ALSA_DEVICE", "default")
IPC_PATH = f"/tmp/mpv-{CLIENT_ID}.sock"
player = None
volume = 50
station_name = None

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

def publish_status(client, state, extra=None):
    data = {"client_id": CLIENT_ID, "state": state, "volume": volume,
            "station_name": station_name, "hostname": socket.gethostname()}
    if extra: data.update(extra)
    client.publish(f"radio/clients/{CLIENT_ID}/status", json.dumps(data), qos=1, retain=True)

def stop_player():
    global player
    if player and player.poll() is None:
        player.terminate()
        try: player.wait(timeout=5)
        except subprocess.TimeoutExpired:
            player.kill()
    player = None
    try: os.unlink(IPC_PATH)
    except FileNotFoundError: pass

def mpv_command(command):
    # MPV JSON IPC; one request per short-lived Unix socket connection.
    import socket as socket_module
    request = json.dumps({"command": command}) + "\n"
    with socket_module.socket(socket_module.AF_UNIX, socket_module.SOCK_STREAM) as s:
        s.settimeout(2)
        s.connect(IPC_PATH)
        s.sendall(request.encode())

def on_message(client, userdata, msg):
    global player, volume, station_name
    try: cmd = json.loads(msg.payload.decode())
    except Exception:
        logging.exception("Invalid command")
        return
    action = cmd.get("command")
    if action == "play":
        url = cmd.get("stream_url", "")
        if not url.startswith(("http://", "https://")):
            logging.error("Rejected non-HTTP(S) stream URL")
            return
        stop_player()
        volume = max(0, min(100, int(cmd.get("volume", volume))))
        station_name = cmd.get("station_id")
        # MPV's volume is set at startup; Pi retains local audio ownership.
        player = subprocess.Popen([
            "/usr/bin/mpv", "--no-video", "--no-terminal", "--really-quiet",
            f"--volume={volume}", f"--audio-device=alsa/{ALSA_DEVICE}",
            f"--input-ipc-server={IPC_PATH}",
            "--stream-lavf-o=reconnect=1,reconnect_streamed=1,reconnect_delay_max=30",
            url
        ])
        publish_status(client, "playing", {"station_id": station_name,
                                           "command_id": cmd.get("command_id")})
    elif action == "stop":
        stop_player()
        publish_status(client, "stopped", {"command_id": cmd.get("command_id")})
    elif action == "volume":
        volume = max(0, min(100, int(cmd.get("volume", volume))))
        if player and player.poll() is None:
            try: mpv_command(["set_property", "volume", volume])
            except Exception: logging.exception("Could not set live MPV volume")
        publish_status(client, "volume_updated", {"command_id": cmd.get("command_id")})

def on_connect(client, userdata, flags, reason_code, properties):
    logging.info("Connected to MQTT broker")
    client.subscribe(f"radio/clients/{CLIENT_ID}/command", qos=1)
    client.publish(f"radio/clients/{CLIENT_ID}/availability", "online", qos=1, retain=True)
    publish_status(client, "idle")

def main():
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=CLIENT_ID)
    if USERNAME: client.username_pw_set(USERNAME, PASSWORD)
    client.on_connect, client.on_message = on_connect, on_message
    client.will_set(f"radio/clients/{CLIENT_ID}/availability", "offline", qos=1, retain=True)
    client.connect(BROKER, PORT, 60)
    try: client.loop_forever()
    finally:
        stop_player()
        client.publish(f"radio/clients/{CLIENT_ID}/availability", "offline", qos=1, retain=True)

if __name__ == "__main__":
    main()
