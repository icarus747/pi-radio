import json, os, sqlite3, time, uuid
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
import paho.mqtt.client as mqtt

DB = os.getenv("DATABASE_PATH", "/data/radio.db")
TOKEN = os.getenv("ADMIN_TOKEN", "")
MQTT_HOST = os.getenv("MQTT_HOST", "localhost")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
clients = {}
ws_clients = set()
mqtt_client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="radio-controller")

def db():
    Path(DB).parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c

def init_db():
    with db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS stations
          (id TEXT PRIMARY KEY, name TEXT NOT NULL, stream_url TEXT NOT NULL)""")
        c.execute("""CREATE TABLE IF NOT EXISTS groups
          (id TEXT PRIMARY KEY, name TEXT NOT NULL, members TEXT NOT NULL)""")
        c.execute("INSERT OR IGNORE INTO stations VALUES (?,?,?)",
                  ("wbpt", "WBPT Classic Rock 106.9", ""))

def on_connect(client, userdata, flags, reason_code, properties):
    client.subscribe("radio/clients/+/status", qos=1)
    client.subscribe("radio/clients/+/availability", qos=1)
    client.subscribe("radio/system/events", qos=1)

def on_message(client, userdata, msg):
    parts = msg.topic.split("/")
    raw = msg.payload.decode("utf-8", "replace")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        payload = {"availability": raw}
    if len(parts) >= 4 and parts[1] == "clients":
        cid = parts[2]
        clients.setdefault(cid, {}).update(payload)
        clients[cid]["last_seen"] = time.time()
        clients[cid]["topic"] = msg.topic

@asynccontextmanager
async def lifespan(app):
    init_db()
    mqtt_client.on_connect = on_connect
    mqtt_client.on_message = on_message
    mqtt_client.connect(MQTT_HOST, MQTT_PORT, 60)
    mqtt_client.loop_start()
    yield
    mqtt_client.loop_stop()
    mqtt_client.disconnect()

app = FastAPI(title="Network Radio Controller", lifespan=lifespan)
app.mount("/static", StaticFiles(directory="app/static"), name="static")

def auth(authorization: str | None):
    if not TOKEN:
        raise HTTPException(500, "ADMIN_TOKEN is not configured")
    if authorization != f"Bearer {TOKEN}":
        raise HTTPException(401, "Invalid bearer token")

@app.get("/")
def index():
    return FileResponse("app/static/index.html")

@app.get("/favicon.ico")
def favicon():
    return FileResponse(
        "app/static/favicon.ico",
        media_type="image/vnd.microsoft.icon"
    )

@app.get("/api/stations")
def stations(authorization: str | None = Header(default=None)):
    auth(authorization)
    with db() as c:
        return [dict(r) for r in c.execute("SELECT id,name,stream_url FROM stations")]

@app.post("/api/stations")
def add_station(body: dict, authorization: str | None = Header(default=None)):
    auth(authorization)
    sid, name, url = body.get("id"), body.get("name"), body.get("stream_url")
    if not sid or not name or not url:
        raise HTTPException(400, "id, name, stream_url are required")
    with db() as c:
        c.execute("INSERT OR REPLACE INTO stations VALUES (?,?,?)", (sid, name, url))
    return {"ok": True}

@app.delete("/api/stations/{station_id}")
def delete_station(station_id: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    with db() as c:
        cur = c.execute("DELETE FROM stations WHERE id=?", (station_id,))
        if cur.rowcount == 0:
            raise HTTPException(404, "Station not found")
    return {"ok": True, "deleted": station_id}

@app.get("/api/clients")
def get_clients(authorization: str | None = Header(default=None)):
    auth(authorization)
    return clients

@app.delete("/api/clients/{client_id}")
def delete_client(client_id: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    if client_id not in clients:
        raise HTTPException(404, "Client not found")
    clients.pop(client_id, None)
    # Also remove the endpoint from saved groups so stale memberships do not remain.
    with db() as c:
        rows = c.execute("SELECT id, members FROM groups").fetchall()
        for row in rows:
            members = json.loads(row["members"])
            if client_id in members:
                members = [member for member in members if member != client_id]
                c.execute("UPDATE groups SET members=? WHERE id=?",
                          (json.dumps(members), row["id"]))
    return {"ok": True, "deleted": client_id}

def publish(client_id: str, command: dict):
    command["command_id"] = str(uuid.uuid4())
    info = mqtt_client.publish(f"radio/clients/{client_id}/command",
                               json.dumps(command), qos=1, retain=False)
    if info.rc != mqtt.MQTT_ERR_SUCCESS:
        raise HTTPException(503, "MQTT publish failed")
    return {"queued": True, "command_id": command["command_id"]}

@app.post("/api/clients/{client_id}/play")
def play(client_id: str, body: dict, authorization: str | None = Header(default=None)):
    auth(authorization)
    station_id = body.get("station_id", "wbpt")
    with db() as c:
        row = c.execute("SELECT * FROM stations WHERE id=?", (station_id,)).fetchone()
    if not row or not row["stream_url"]:
        raise HTTPException(400, "Station URL is not configured yet")
    return publish(client_id, {"command": "play", "station_id": station_id,
                               "stream_url": row["stream_url"],
                               "volume": int(body.get("volume", 50))})

@app.post("/api/clients/{client_id}/{action}")
def client_action(client_id: str, action: str, body: dict | None = None,
                  authorization: str | None = Header(default=None)):
    auth(authorization)
    body = body or {}
    if action == "stop":
        return publish(client_id, {"command": "stop"})
    if action == "volume":
        volume = int(body.get("volume", -1))
        if not 0 <= volume <= 100: raise HTTPException(400, "volume must be 0..100")
        return publish(client_id, {"command": "volume", "volume": volume})
    raise HTTPException(404, "Unknown action")

@app.post("/api/groups")
def create_group(body: dict, authorization: str | None = Header(default=None)):
    auth(authorization)
    gid, name, members = body.get("id"), body.get("name"), body.get("members", [])
    if not gid or not name or not isinstance(members, list):
        raise HTTPException(400, "id, name and members[] required")
    with db() as c:
        c.execute("INSERT OR REPLACE INTO groups VALUES (?,?,?)",
                  (gid, name, json.dumps(members)))
    return {"ok": True}

@app.get("/api/groups")
def list_groups(authorization: str | None = Header(default=None)):
    auth(authorization)
    with db() as c:
        return [{"id": r["id"], "name": r["name"], "members": json.loads(r["members"])}
                for r in c.execute("SELECT * FROM groups")]

@app.post("/api/groups/{group_id}/play")
def group_play(group_id: str, body: dict, authorization: str | None = Header(default=None)):
    auth(authorization)
    with db() as c:
        row = c.execute("SELECT * FROM groups WHERE id=?", (group_id,)).fetchone()
    if not row: raise HTTPException(404, "Group not found")
    results = {}
    for cid in json.loads(row["members"]):
        try:
            results[cid] = play(cid, body, f"Bearer {TOKEN}")
        except HTTPException as e:
            results[cid] = {"error": e.detail}
    return results
