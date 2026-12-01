# Network Radio (starter implementation)

Distributed internet-radio controller: Ubuntu Docker host + one or more native Raspberry Pi audio clients.
Find a streaming URL for your favorite radio stations and add to the database.  (See Find Station URL)
Now you can select the radio station of interest and it will be played by the Raspberry Pi to its connected audio output.

![alt text](image.png)

## Important status / limitations

This is a runnable starter scaffold, not yet a production-hardened deployment.
- WBPT is seeded in SQLite, but its direct stream URL is intentionally blank until verified.
- Mosquitto is configured anonymously on LAN for initial lab bring-up. **Do not expose port 1883 outside a trusted LAN.** Before production, enable per-client credentials, ACLs, and preferably TLS.
- Browser API access uses a bearer token. The token is stored in browser memory only while the page is open.
- Volume command/status plumbing is present, but live MPV volume adjustment is a TODO; add MPV IPC before relying on remote volume.
- Group creation and group play are implemented, but UI group management is not yet included.
- The web UI supports selecting a station per client, playing it, and deleting a selected station from the library. Deleting a station does not stop an already-playing client.
- Multi-room start is best-effort, not sample-accurate synchronized playback.
- Pi client needs MPV and the correct ALSA device configured.

## Ubuntu Docker host

```bash
sudo apt update
sudo apt install -y docker.io docker-compose-v2
sudo systemctl enable --now docker
cp .env.example .env
# Edit .env and set a long random ADMIN_TOKEN
docker compose up -d --build
```

Open `http://UBUNTU-SERVER-IP:8080`.

Get the broker LAN IP from the Ubuntu host:
```bash
hostname -I
```

## Raspberry Pi client

Install OS packages:
```bash
sudo apt update
sudo apt install -y mpv alsa-utils python3-venv
aplay -l
```

Create a dedicated user and install:
```bash
sudo useradd --system --create-home --groups audio,users radio 
sudo mkdir -p /opt/network-radio /etc/network-radio
sudo cp pi-client/radio_client.py pi-client/requirements.txt /opt/network-radio/
sudo python3 -m venv /opt/network-radio/venv
sudo /opt/network-radio/venv/bin/pip install -r /opt/network-radio/requirements.txt
```

Create `/etc/network-radio/client.env`:
```ini
MQTT_HOST=192.168.1.10
MQTT_PORT=1883
RADIO_CLIENT_ID=living-room
ALSA_DEVICE=default
# Set MQTT_USERNAME and MQTT_PASSWORD after broker authentication is enabled.
```

Copy service:
```bash
sudo cp pi-client/radio-client.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now radio-client
sudo journalctl -u radio-client -f
```

If `aplay -l` identifies a named IQaudIO card, test it with:
```bash
speaker-test -D plughw:CARD=sndrpihifiberry,DEV=0 -c 2
```
Use the actual card identifier shown by `aplay -l`; do not assume this example name.

## First bring-up sequence

1. Start Docker services.
2. Install and start one Pi client.
3. Open the web UI and enter the ADMIN_TOKEN.
4. Confirm the Pi appears under Audio endpoints.
5. Add a verified WBPT stream URL in the station form.
6. Press Play WBPT.

## API examples

```bash
TOKEN='your-admin-token'
curl -H "Authorization: Bearer $TOKEN" http://SERVER:8080/api/clients
curl -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \\
  -d '{"id":"wbpt","name":"WBPT Classic Rock 106.9","stream_url":"https://VERIFIED-STREAM-URL"}' \\
  http://SERVER:8080/api/stations
```

## Find Station URL

1. Open the station's web player in Firefox.
2. Press F12 (or Ctrl+Shift+E) to open the Network tab.
3. Filter by Media, or by XHR if nothing shows up.
4. Press play on the stream.
5. Look for a request whose name often ends in .mp3, .aac, /stream or a mount point name. For HLS streams you may see .m3u8, .m3u or .pls instead. 
6. Right-click the request and choose Copy → Copy URL. 
7. Test the URL by pasting it into VLC (Media → Open Network Stream) or into a browser tab.