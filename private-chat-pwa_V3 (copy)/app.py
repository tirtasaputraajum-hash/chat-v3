# TAMBAHKAN

active_users = {}
last_seen = {}
import io, json, os, re, sqlite3, threading, time
from datetime import datetime, timedelta
from flask import Flask, abort, jsonify, render_template, request, send_file, redirect
from flask_socketio import SocketIO, emit, join_room
try:
    from pywebpush import WebPushException, webpush
except ImportError:  # pragma: no cover
    WebPushException = Exception
    webpush = None

app = Flask(__name__)
# Kunci rahasia untuk sesi aplikasi Bapak
app.config["SECRET_KEY"] = "lalapan-sambangan-2026"
app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024 # Limit upload 100MB

# Inisialisasi SocketIO untuk chat real-time, status online, dan typing
socketio = SocketIO(app, cors_allowed_origins="*", async_mode='threading')

# Lock agar database tidak error saat diakses banyak proses sekaligus
_db_lock = threading.Lock()
# Kamus untuk memantau siapa saja yang sedang buka aplikasi
active_users = {} 
_push_lock = threading.Lock()
push_subscriptions = {}
_call_lock = threading.Lock()
pending_calls = {}
call_sessions = {}
PENDING_CALL_TTL_SECONDS = 120
APP_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_VAPID_PRIVATE_KEY_PATH = os.path.join(APP_DIR, "private_key.pem")
DEFAULT_VAPID_PUBLIC_KEY_PATH = os.path.join(APP_DIR, "vapid_public_key.txt")

VAPID_PUBLIC_KEY = os.getenv("VAPID_PUBLIC_KEY", "").strip()
VAPID_PRIVATE_KEY = os.getenv("VAPID_PRIVATE_KEY", "").strip()
VAPID_SUBJECT = os.getenv("VAPID_SUBJECT", "mailto:admin@example.com").strip()
DEFAULT_ICE_SERVERS = [
    {"urls": ["stun:stun.l.google.com:19302", "stun:stun1.l.google.com:19302"]}
]

if not VAPID_PUBLIC_KEY and os.path.exists(DEFAULT_VAPID_PUBLIC_KEY_PATH):
    with open(DEFAULT_VAPID_PUBLIC_KEY_PATH, "r", encoding="utf-8") as f:
        VAPID_PUBLIC_KEY = f.read().strip()
if not VAPID_PRIVATE_KEY and os.path.exists(DEFAULT_VAPID_PRIVATE_KEY_PATH):
    VAPID_PRIVATE_KEY = DEFAULT_VAPID_PRIVATE_KEY_PATH

# Database SQLite berjalan di RAM (Memory) agar super cepat
db = sqlite3.connect("chat.db", check_same_thread=False)
db.row_factory = sqlite3.Row

def push_enabled():
    return bool(webpush and VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY)

def parse_ice_server_entry(raw):
    if isinstance(raw, str):
        urls = [item.strip() for item in raw.split(",") if item.strip()]
        return {"urls": urls} if urls else None
    if isinstance(raw, dict):
        urls = raw.get("urls")
        if isinstance(urls, str):
            urls = [urls.strip()] if urls.strip() else []
        elif isinstance(urls, list):
            urls = [str(item).strip() for item in urls if str(item).strip()]
        else:
            urls = []
        if not urls:
            return None

        entry = {"urls": urls}
        username = str(raw.get("username", "")).strip()
        credential = str(raw.get("credential", "")).strip()
        credential_type = str(raw.get("credentialType", "")).strip()
        if username:
            entry["username"] = username
        if credential:
            entry["credential"] = credential
        if credential_type:
            entry["credentialType"] = credential_type
        return entry
    return None

def load_ice_servers():
    raw = os.getenv("WEBRTC_ICE_SERVERS", "").strip()
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                servers = [entry for entry in (parse_ice_server_entry(item) for item in parsed) if entry]
                if servers:
                    return servers
            elif isinstance(parsed, dict):
                entry = parse_ice_server_entry(parsed)
                if entry:
                    return [entry]
        except Exception:
            pass

    turn_urls = [item.strip() for item in os.getenv("TURN_URLS", "").split(",") if item.strip()]
    if turn_urls:
        entry = {"urls": turn_urls}
        turn_username = os.getenv("TURN_USERNAME", "").strip()
        turn_password = os.getenv("TURN_PASSWORD", "").strip()
        if turn_username:
            entry["username"] = turn_username
        if turn_password:
            entry["credential"] = turn_password
        return DEFAULT_ICE_SERVERS + [entry]

    return DEFAULT_ICE_SERVERS

def send_push_notification(sender, payload):
    if not push_enabled():
        return

    stale_endpoints = []
    with _push_lock:
        targets = list(push_subscriptions.items())

    for endpoint, info in targets:
        if sender and info.get("sender") == sender:
            continue
        try:
            webpush(
                subscription_info=info["subscription"],
                data=json.dumps(payload),
                vapid_private_key=VAPID_PRIVATE_KEY,
                vapid_claims={"sub": VAPID_SUBJECT},
            )
        except WebPushException as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status in (404, 410):
                stale_endpoints.append(endpoint)
        except Exception:
            continue

    if stale_endpoints:
        with _push_lock:
            for endpoint in stale_endpoints:
                push_subscriptions.pop(endpoint, None)

def set_pending_call(room, sender, is_video, request_id):
    with _call_lock:
        pending_calls[room] = {
            "room": room,
            "sender": sender,
            "isVideo": bool(is_video),
            "requestId": request_id,
            "startedAt": time.time(),
        }

def clear_pending_call(room, request_id=None):
    with _call_lock:
        call = pending_calls.get(room)
        if not call:
            return
        if request_id and call.get("requestId") != request_id:
            return
        pending_calls.pop(room, None)

def get_pending_call(room):
    with _call_lock:
        call = pending_calls.get(room)
        if not call:
            return None
        if time.time() - call.get("startedAt", 0) > PENDING_CALL_TTL_SECONDS:
            pending_calls.pop(room, None)
            return None
        return dict(call)

def init_db():
    """Membuat tabel chat dengan dukungan fitur Balas (parent_id)"""
    with _db_lock:
        db.execute("""
            CREATE TABLE IF NOT EXISTS chat (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room TEXT NOT NULL,
                sender TEXT NOT NULL,
                kind TEXT NOT NULL,
                body TEXT,
                mime TEXT,
                data BLOB,
                filename TEXT,
                parent_id INTEGER,
                parent_msg TEXT,
                reactions TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            )
        """)
        cols = db.execute("PRAGMA table_info(chat)").fetchall()
        col_names = {c["name"] for c in cols}
        if "reactions" not in col_names:
            db.execute("ALTER TABLE chat ADD COLUMN reactions TEXT NOT NULL DEFAULT '{}'")
        db.commit()

def get_bali_time():
    """Mengambil waktu WITA (Bali)"""
    return (datetime.utcnow() + timedelta(hours=8)).strftime("%H:%M")

def parse_reactions(raw):
    try:
        parsed = json.loads(raw or "{}")
    except Exception:
        return {}
    return parsed if isinstance(parsed, dict) else {}

def normalize_reaction_payload(raw):
    if isinstance(raw, dict):
        reaction_type = str(raw.get("type", "")).strip().lower()
        reaction_value = str(raw.get("value", "")).strip()
        if reaction_type not in ("builtin", "custom") or not reaction_value:
            return None
        if reaction_type == "builtin":
            reaction_value = re.sub(r"[^0-9]", "", reaction_value)
            if not reaction_value:
                return None
        return {"type": reaction_type, "value": reaction_value}
    if isinstance(raw, str):
        safe = re.sub(r"[^0-9]", "", raw.strip())
        if not safe:
            return None
        return {"type": "builtin", "value": safe}
    return None

def serialize_chat_row(row):
    return {
        "id": row["id"],
        "sender": row["sender"],
        "kind": row["kind"],
        "text": row["body"],
        "url": f"/media/{row['id']}" if row["kind"] in ("image", "video") else None,
        "parent_id": row["parent_id"],
        "parent_msg": row["parent_msg"],
        "reactions": parse_reactions(row["reactions"]),
        "time": row["created_at"],
    }

def emit_history():
    with _db_lock:
        rows = db.execute("SELECT * FROM chat ORDER BY id ASC").fetchall()
    emit("history", [serialize_chat_row(r) for r in rows])

def emit_online_status():
    users = list(set(active_users.values()))
    emit("online_status", {
        "users": users,
        "lastSeenMap": dict(last_seen)
    }, to="private_shared_zone")

def save_system_message(room, text, sender="Sistem"):
    now = get_bali_time()
    with _db_lock:
        cur = db.execute(
            "INSERT INTO chat (room, sender, kind, body, created_at) VALUES (?, ?, 'call_log', ?, ?)",
            (room, sender, text, now)
        )
        db.commit()
        row = db.execute("SELECT * FROM chat WHERE id = ?", (cur.lastrowid,)).fetchone()
    if row:
        socketio.emit("new_msg", serialize_chat_row(row), to="private_shared_zone")

def remember_call_session(room, sender, is_video, request_id):
    if not room or not request_id:
        return
    call_sessions[request_id] = {
        "room": room,
        "sender": sender,
        "isVideo": bool(is_video),
        "accepted": False,
        "status": "ringing",
    }

def update_call_status(room, request_id, status):
    if not room or not request_id:
        return
    session = call_sessions.get(request_id)
    if not session:
        session = {"room": room, "isVideo": True, "accepted": False, "status": "ringing"}
        call_sessions[request_id] = session
    session["room"] = room
    session["status"] = status
    if status == "accept":
        session["accepted"] = True

def maybe_log_call_status(room, request_id, status):
    if not room or not request_id:
        return
    session = call_sessions.get(request_id) or {}
    is_video = session.get("isVideo", True)
    call_label = "Video call" if is_video else "Voice call"
    already_logged = session.get("loggedFinal")
    if status == "accept":
        save_system_message(room, f"{call_label} diterima")
    elif status == "reject" and not already_logged:
        session["loggedFinal"] = True
        save_system_message(room, f"{call_label} ditolak")
    elif status == "missed" and not already_logged:
        session["loggedFinal"] = True
        save_system_message(room, f"{call_label} tidak terjawab")
    elif status == "end" and session.get("accepted") and not already_logged:
        session["loggedFinal"] = True
        save_system_message(room, f"{call_label} selesai")
    call_sessions[request_id] = session

def send_push_notification_to(target_sender, payload):
    if not push_enabled() or not target_sender:
        return
    stale_endpoints = []
    with _push_lock:
        targets = list(push_subscriptions.items())

    for endpoint, info in targets:
        if info.get("sender") != target_sender:
            continue
        try:
            webpush(
                subscription_info=info["subscription"],
                data=json.dumps(payload),
                vapid_private_key=VAPID_PRIVATE_KEY,
                vapid_claims={"sub": VAPID_SUBJECT},
            )
        except WebPushException as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status in (404, 410):
                stale_endpoints.append(endpoint)
        except Exception:
            continue

    if stale_endpoints:
        with _push_lock:
            for endpoint in stale_endpoints:
                push_subscriptions.pop(endpoint, None)

@socketio.on("ping_check")
def on_ping_check(data):
    emit("pong_check", data, to=request.sid)
    emit("partner_heartbeat", data, to="private_shared_zone", include_self=False)

@app.route("/")
def home(): 
    """Otomatis masuk ke room bapak jika buka alamat utama"""
    return redirect("/cancer")

@app.route("/<room_slug>")
def index(room_slug):
    """Menampilkan halaman chat sesuai room (cancer atau pisces)"""
    if not re.match(r"^[a-z0-9_-]+$", room_slug): abort(404)
    return render_template("index.html", room=room_slug)

@app.route("/media/<int:mid>")
def get_media(mid):
    """Fungsi untuk menampilkan foto atau video yang sudah diupload"""
    with _db_lock:
        row = db.execute("SELECT mime, data FROM chat WHERE id=?", (mid,)).fetchone()
    if not row: return "404", 404
    return send_file(io.BytesIO(row["data"]), mimetype=row["mime"])

@app.get("/push/public-key")
def push_public_key():
    if not push_enabled():
        return jsonify({"enabled": False, "publicKey": ""})
    return jsonify({"enabled": True, "publicKey": VAPID_PUBLIC_KEY})

@app.get("/webrtc/config")
def webrtc_config():
    return jsonify({"iceServers": load_ice_servers()})

@app.post("/push/subscribe")
def push_subscribe():
    body = request.get_json(silent=True) or {}
    subscription = body.get("subscription")
    sender = body.get("sender", "")
    if not isinstance(subscription, dict):
        return jsonify({"ok": False, "error": "invalid subscription"}), 400
    endpoint = subscription.get("endpoint")
    if not endpoint:
        return jsonify({"ok": False, "error": "missing endpoint"}), 400

    with _push_lock:
        push_subscriptions[endpoint] = {"sender": sender, "subscription": subscription}
    return jsonify({"ok": True})

@app.post("/push/unsubscribe")
def push_unsubscribe():
    body = request.get_json(silent=True) or {}
    endpoint = body.get("endpoint")
    subscription = body.get("subscription")
    if not endpoint and isinstance(subscription, dict):
        endpoint = subscription.get("endpoint")
    if endpoint:
        with _push_lock:
            push_subscriptions.pop(endpoint, None)
    return jsonify({"ok": True})

@app.post("/upload/<room>")
def upload(room):
    """Menangani kiriman foto/video dari tombol plus (+ atau galeri)"""
    file = request.files.get("file")
    if not file or not getattr(file, "mimetype", ""):
        return jsonify({"ok": False, "error": "missing file"}), 400
    sender = request.form.get("sender", "Pejuang")
    parent_id = request.form.get("parent_id")
    client_upload_id = request.form.get("client_upload_id")
    parent_msg = request.form.get("parent_msg")
    kind = "image" if "image" in file.mimetype else "video"
    now = get_bali_time()
    
    with _db_lock:
        cur = db.execute(
            "INSERT INTO chat (room, sender, kind, mime, data, filename, parent_id, parent_msg, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (room, sender, kind, file.mimetype, file.read(), file.filename, parent_id, parent_msg, now)
        )
        db.commit()
        last_id = cur.lastrowid
        row = db.execute("SELECT * FROM chat WHERE id = ?", (last_id,)).fetchone()

    msg = serialize_chat_row(row)
    if client_upload_id:
        msg["clientUploadId"] = client_upload_id
    # Beritahu pasangan kalau ada foto/video baru masuk
    socketio.emit("new_msg", msg, to="private_shared_zone")
    send_push_notification(sender, {
        "title": f"Pesan media dari {sender}",
        "body": "Mengirim gambar" if kind == "image" else "Mengirim video",
        "tag": f"chat-media-{last_id}",
        "url": f"/{room}",
    })
    return jsonify(msg)

@socketio.on("join")
def on_join(data):
    join_room("private_shared_zone")

    sender = data.get("sender")
    active_users[request.sid] = sender

    # ===== STATUS =====
    emit_online_status()

    # ===== HISTORY (INI PENTING) =====
    emit_history()
    pending = get_pending_call(data.get("room"))
    if pending and pending.get("sender") != sender:
        emit("pending_call", pending)

@socketio.on("disconnect")
def on_disconnect():
    sender = active_users.get(request.sid)

    if sender:
        # simpan waktu terakhir
        last_seen[sender] = int(time.time() * 1000)

        # hapus dari user aktif
        active_users.pop(request.sid, None)

    emit_online_status()

@socketio.on("send_text")
def on_send_text(data):
    """Menangani pengiriman pesan teks (termasuk fitur Balas)"""
    now = get_bali_time()
    with _db_lock:
        cur = db.execute(
            "INSERT INTO chat (room, sender, kind, body, parent_id, parent_msg, created_at) VALUES (?, ?, 'text', ?, ?, ?, ?)", 
            (data['room'], data['sender'], data['text'], data.get('parent_id'), data.get('parent_msg'), now)
        )
        db.commit()
        data["id"] = cur.lastrowid
        
    data["kind"] = "text"
    data["reactions"] = {}
    data["time"] = now
    socketio.emit("new_msg", data, to="private_shared_zone")
    send_push_notification(data.get("sender"), {
        "title": f"Pesan baru dari {data.get('sender', 'Pasangan')}",
        "body": (data.get("text") or "Pesan baru")[:120],
        "tag": f"chat-text-{data['id']}",
        "url": f"/{data.get('room', 'cancer')}",
    })

@socketio.on("typing")
def on_typing(data):
    """Menangani status 'sedang mengetik...'"""
    emit("is_typing", data, include_self=False, to="private_shared_zone")

@socketio.on("call_signal")
def on_call_signal(data):
    """Relay sinyal panggilan (end/reject) ke lawan bicara."""
    room = data.get("room")
    signal_type = data.get("type")
    request_id = data.get("requestId")

    if signal_type == "incoming" and room:
        set_pending_call(room, data.get("sender"), data.get("isVideo", True), request_id)
        remember_call_session(room, data.get("sender"), data.get("isVideo", True), request_id)
    elif signal_type in ("end", "reject", "accept") and room:
        clear_pending_call(room, request_id)
    elif signal_type == "missed" and room:
        clear_pending_call(room, request_id)

    if room and request_id:
        update_call_status(room, request_id, signal_type)
        maybe_log_call_status(room, request_id, signal_type)

    emit("call_signal", data, include_self=False, to="private_shared_zone")
    if signal_type == "incoming":
        is_video = data.get("isVideo", True)
        send_push_notification(data.get("sender"), {
            "title": f"Panggilan dari {data.get('sender', 'Pasangan')}",
            "body": "Video call masuk" if is_video else "Voice call masuk",
            "tag": f"incoming-call-{request_id or 'default'}",
            "url": f"/{data.get('room', 'cancer')}",
            "requireInteraction": True,
        })

@socketio.on("webrtc_signal")
def on_webrtc_signal(data):
    """Relay sinyal WebRTC (offer/answer/ice) antar klien."""
    if not isinstance(data, dict):
        return
    signal_type = data.get("type")
    if signal_type not in ("offer", "answer", "ice"):
        return
    emit("webrtc_signal", data, include_self=False, to="private_shared_zone")

@socketio.on("alarm_signal")
def on_alarm_signal(data):
    room = data.get("room")
    sender = data.get("sender")
    if room != "cancer" or sender != "SANG PENANTI":
        return
    payload = {
        "title": "Alarm dari pasangan",
        "body": data.get("message") or "Bangun, ada panggilan perhatian.",
        "tag": f"alarm-{int(time.time())}",
        "url": "/pisces",
        "requireInteraction": True,
        "kind": "alarm",
    }
    socketio.emit("alarm_signal", payload, to="private_shared_zone", include_self=False)
    send_push_notification_to("SABAR", payload)


@socketio.on("edit_msg")
def on_edit_msg(data):
    """Menangani pengeditan pesan yang sudah terkirim"""
    with _db_lock:
        db.execute("UPDATE chat SET body = ? WHERE id = ?", (data['new_text'] + " (diedit)", data['id']))
        db.commit()
    socketio.emit("msg_edited", {"id": data['id'], "new_text": data['new_text'] + " (diedit)"}, to="private_shared_zone")

@socketio.on("delete_msg")
def on_delete_msg(data):
    """Menghapus satu pesan tertentu"""
    with _db_lock:
        db.execute("DELETE FROM chat WHERE id = ?", (data['id'],))
        db.commit()
    socketio.emit("msg_deleted", {"id": data['id']}, to="private_shared_zone")

@socketio.on("react_msg")
def on_react_msg(data):
    """Tambah/ubah/hapus reaction kecil yang menempel di bubble."""
    mid = data.get("id")
    sender = data.get("sender")
    reaction = normalize_reaction_payload(data.get("reaction"))
    if not mid or not sender or not reaction:
        return

    with _db_lock:
        row = db.execute("SELECT reactions FROM chat WHERE id = ?", (mid,)).fetchone()
        if not row:
            return
        reactions = parse_reactions(row["reactions"])

        # Toggle reaction milik pengirim.
        current_reaction = normalize_reaction_payload(reactions.get(sender))
        if current_reaction == reaction:
            reactions.pop(sender, None)
        else:
            reactions[sender] = reaction

        db.execute("UPDATE chat SET reactions = ? WHERE id = ?", (json.dumps(reactions), mid))
        db.commit()

    socketio.emit("msg_reacted", {"id": mid, "reactions": reactions}, to="private_shared_zone")

@socketio.on("wipe")
def on_wipe():
    """Fungsi tombol sampah: Hapus semua chat tanpa sisa"""
    with _db_lock:
        db.execute("DELETE FROM chat")
        db.commit()
    socketio.emit("cleared", to="private_shared_zone")

# Jalankan database saat aplikasi mulai
init_db()

if __name__ == "__main__":
    # Jalankan server pada port 5000
    port = int(os.getenv("PORT", "5000"))
    socketio.run(app, host="0.0.0.0", port=port, log_output=False)
