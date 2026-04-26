## TURN Setup

Project ini sudah bisa memuat ICE server dari endpoint `GET /webrtc/config`.
Secara default aplikasi hanya memakai public STUN Google. Untuk jaringan sulit, set TURN lewat environment server aplikasi.

### Environment paling sederhana

Set di proses Flask/Gunicorn:

```bash
export TURN_URLS="turn:turn.example.com:3478?transport=udp,turn:turn.example.com:3478?transport=tcp,turns:turn.example.com:5349?transport=tcp"
export TURN_USERNAME="privatechat"
export TURN_PASSWORD="CHANGE_ME_STRONG_PASSWORD"
```

Lalu restart aplikasi.

### Opsi JSON penuh

Kalau butuh lebih dari satu entri ICE server, pakai:

```bash
export WEBRTC_ICE_SERVERS='[
  {"urls":["stun:stun.l.google.com:19302","stun:stun1.l.google.com:19302"]},
  {"urls":["turn:turn.example.com:3478?transport=udp","turn:turn.example.com:3478?transport=tcp"],"username":"privatechat","credential":"CHANGE_ME_STRONG_PASSWORD"},
  {"urls":["turns:turn.example.com:5349?transport=tcp"],"username":"privatechat","credential":"CHANGE_ME_STRONG_PASSWORD"}
]'
```

Kalau `WEBRTC_ICE_SERVERS` diisi, variabel `TURN_URLS`, `TURN_USERNAME`, `TURN_PASSWORD` diabaikan.

### Coturn

Contoh konfigurasi ada di [turnserver.conf.example](/home/kts/private-chat-pwa/deploy/coturn/turnserver.conf.example).

Poin minimal:

1. Install `coturn`.
2. Siapkan DNS mis. `turn.example.com` ke IP publik VPS.
3. Buka firewall untuk:
   - `3478/tcp`
   - `3478/udp`
   - `5349/tcp`
   - range relay `49160-49200/tcp`
   - range relay `49160-49200/udp`
4. Isi `realm`, `external-ip`, `cert`, `pkey`, dan secret/password.
5. Jalankan service `coturn`.

### Catatan penting

- `turn:` tanpa TLS lebih ringan, tapi `turns:` biasanya lebih stabil di jaringan kantor/hotel/operator yang ketat.
- Kalau aplikasi diakses via HTTPS, prioritaskan juga endpoint `turns:`.
- Username/password statis cukup untuk setup awal. Untuk produksi yang lebih ketat, naikkan ke ephemeral TURN credential.
