"""Modo Animals con ambilight del video: reproduce una linea de tiempo de color por LED.

La linea de tiempo (fichero .anv) se calcula una sola vez a partir del video (ver
tools/build_video_timeline.py) y NO se publica: se copia a /data del add-on. Aqui se lee,
se interpola entre fotogramas (2 por segundo) y se reproduce por reloj, reenganchando el
reloj al empezar cada pista (titulo + posicion de Music Assistant/Spotify, o Vinyl Listener).
Solo stdlib.
"""
import json
import re
import struct
import threading
import time
import urllib.request
import zlib
from datetime import datetime, timezone

MAGIC = b"ANV1"
DEFAULT_STARTS = {"potw1": 3.0, "dogs": 92.0, "pigs": 1116.0, "sheep": 1803.0, "potw2": 2420.0}   # s en el video


# ------------------------------------------------------------------ formato
def write_anv(path, frames, leds, fps, anchors=None):
    """frames: bytes de n*len(leds)*3 (RGB por LED, uint8). Cabecera JSON + payload zlib."""
    per = len(leds) * 3
    assert len(frames) % per == 0
    n = len(frames) // per
    head = json.dumps({"fps": fps, "leds": leds, "frames": n, "duration": n / fps,
                       "anchors": anchors or DEFAULT_STARTS}).encode()
    with open(path, "wb") as f:
        f.write(MAGIC + struct.pack("<I", len(head)) + head + zlib.compress(frames, 6))


class VideoTimeline:
    """Color por LED en cualquier instante t (s del video), interpolando entre fotogramas."""

    def __init__(self, path, sat=1.5, gain=1.8, gamma=1.0):
        with open(path, "rb") as f:
            raw = f.read()
        if raw[:4] != MAGIC:
            raise ValueError("fichero .anv no valido")
        hl = struct.unpack("<I", raw[4:8])[0]
        self.head = json.loads(raw[8:8 + hl])
        self.data = zlib.decompress(raw[8 + hl:])
        self.leds, self.fps, self.n = self.head["leds"], self.head["fps"], self.head["frames"]
        self.duration, self.starts = self.head["duration"], self.head.get("anchors", DEFAULT_STARTS)
        self.per, self.sat, self.gain, self.gamma = len(self.leds) * 3, sat, gain, gamma
        if len(self.data) != self.n * self.per:
            raise ValueError("tamano de datos inesperado")

    def done(self, t): return t >= self.duration

    def frame(self, t):
        """{led: (r, g, b)} con saturacion y ganancia aplicadas."""
        p = min(max(t, 0.0), self.duration - 1e-6) * self.fps
        i = int(p)
        f = p - i
        a = self.data[i * self.per:(i + 1) * self.per]
        j = min(i + 1, self.n - 1)
        b = self.data[j * self.per:(j + 1) * self.per]
        out = {}
        for k, led in enumerate(self.leds):
            c = [a[3 * k + m] + (b[3 * k + m] - a[3 * k + m]) * f for m in range(3)]
            lum = 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
            out[led] = tuple(255.0 * (min(255.0, max(0.0, (lum + (x - lum) * self.sat) * self.gain)) / 255.0) ** self.gamma
                             for x in c)                  # gamma < 1 levanta los oscuros (el video es muy oscuro)
        return out


class VideoClock:
    """Reloj del video: avanza en tiempo real y se puede reenganchar (anchor) a un instante."""

    def __init__(self): self.t0, self.v0 = None, 0.0

    def anchor(self, now, t_video): self.t0, self.v0 = now, t_video

    def time(self, now): return self.v0 + (now - self.t0 if self.t0 is not None else 0.0)


# ------------------------------------------------------------------ pistas
def track_key(title, clock_t=0.0, starts=DEFAULT_STARTS):
    """Titulo -> clave de pista ('potw1','dogs','pigs','sheep','potw2') o None.
    'Pigs on the Wing' sin numero se decide por la posicion del reloj (antes o despues de la mitad)."""
    t = re.sub(r"[^a-z0-9 ]", " ", (title or "").lower())
    t = re.sub(r"\s+", " ", t).strip()
    if "pigs on the wing" in t:
        if re.search(r"\b(2|two|ii|part 2|pt 2)\b", t):
            return "potw2"
        if re.search(r"\b(1|one|i|part 1|pt 1)\b", t):
            return "potw1"
        return "potw1" if abs(clock_t - starts["potw1"]) <= abs(clock_t - starts["potw2"]) else "potw2"
    if t.startswith("dogs"):
        return "dogs"
    if t.startswith("pigs"):
        return "pigs"
    if t.startswith("sheep"):
        return "sheep"
    return None


def _age_seconds(updated_at):
    try:
        return max(0.0, (datetime.now(timezone.utc) - datetime.fromisoformat(updated_at)).total_seconds())
    except (TypeError, ValueError):
        return 0.0


def find_track(states, clock_t=0.0, vinyl_entity="sensor.vinyl_listener_vinyl_title",
               vinyl_artist="sensor.vinyl_listener_vinyl_artist", starts=DEFAULT_STARTS):
    """Pista de Animals que suena ahora segun HA. Devuelve {'key','source','position'} o None.
    position = segundos dentro de la pista si el reproductor los da (si no, None)."""
    for e in states:
        i, a = e["entity_id"], e.get("attributes", {})
        if not i.startswith("media_player.") or e["state"] != "playing" or a.get("device_class") == "tv":
            continue
        if any(x in i for x in ("chromecast", "samsung", "adb")):
            continue
        artist = (a.get("media_artist") or "").lower()
        if artist and "pink floyd" not in artist:
            continue
        key = track_key(a.get("media_title"), clock_t, starts)
        if key:
            pos = a.get("media_position")
            if pos is not None:
                pos = float(pos) + _age_seconds(a.get("media_position_updated_at"))
            return {"key": key, "source": "player", "position": pos}
    by_id = {e["entity_id"]: e for e in states}
    v = by_id.get(vinyl_entity)
    if v and v["state"] not in ("unknown", "unavailable", "", "Idle", "idle"):
        artist = (by_id.get(vinyl_artist, {}).get("state") or "").lower()
        key = track_key(v["state"], clock_t, starts)
        if key and (not artist or "pink floyd" in artist):
            return {"key": key, "source": "vinyl", "position": None}
    return None


class AnimalsAnchor(threading.Thread):
    """Vigila HA y, al cambiar de pista de Animals, deja en `event` (clave, fuente, posicion, momento)."""

    def __init__(self, ha, clock, interval=3.0, starts=DEFAULT_STARTS, log=print, **kw):
        super().__init__(daemon=True)
        self.ha, self.clock, self.interval, self.starts, self.log, self.kw = ha, clock, interval, starts, log, kw
        self.active, self.event, self._last = threading.Event(), None, None

    def poll(self, now=None):
        now = time.monotonic() if now is None else now
        found = find_track(self.ha.states(), self.clock.time(now), starts=self.starts, **self.kw)
        if not found:
            return
        # position reenganchada solo si cambia la pista (o la primera vez); el reloj corre solo despues
        if found["key"] != self._last:
            self._last = found["key"]
            self.event = {**found, "at": now}
            self.log(f"animals: pista {found['key']} ({found['source']}), posicion {found['position']}")

    def run(self):
        while True:
            time.sleep(self.interval)
            if self.active.is_set():
                try:
                    self.poll()
                except Exception as e:
                    self.log(f"animals: sin lectura de HA ({type(e).__name__})")
            else:
                self._last = None


def download(url, path, timeout=60):
    """Descarga el .anv (una sola vez) desde una URL de la red local."""
    with urllib.request.urlopen(url, timeout=timeout) as r, open(path, "wb") as f:
        f.write(r.read())
