"""Que se esta reproduciendo -> paleta de colores para la tira.

Cadena: sesion multimedia de Android (via HA, androidtv.adb_command) -> titulo y estado
-> catalogo publico Cinemeta (el de Stremio, sin clave) -> poster -> 3 colores.
Si falla el poster, se usa una paleta por genero. Publica el estado en
sensor.tele_now_playing para que HA pueda usarlo (p. ej. brillo en pausa).
Dependencias: stdlib + Pillow.
"""
import colorsys
import io
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request

CINEMETA = "https://v3-cinemeta.strem.io"
ADB_CMD = "dumpsys media_session | grep -E 'package=|state=PlaybackState|metadata:'"
EPISODE = re.compile(r"^(?P<name>.+?),\s*S\d+E\d+(?:\s*-.*)?$")

# Paletas de reserva por genero: (oscuro, medio, claro). Orden = prioridad.
GENRE_COLORS = (
    ("Horror", ((70, 8, 10), (150, 20, 25), (230, 70, 50))),
    ("Sci-Fi", ((10, 30, 90), (20, 110, 200), (120, 220, 255))),
    ("Fantasy", ((60, 30, 10), (190, 110, 30), (240, 200, 110))),
    ("Action", ((90, 20, 10), (220, 80, 20), (255, 190, 60))),
    ("Animation", ((60, 40, 140), (230, 90, 160), (250, 220, 80))),
    ("Comedy", ((180, 90, 10), (240, 170, 30), (255, 230, 120))),
    ("Romance", ((100, 20, 60), (210, 70, 110), (255, 170, 170))),
    ("Documentary", ((10, 60, 70), (40, 130, 130), (180, 220, 200))),
)
DEFAULT_COLORS = ((20, 70, 100), (60, 140, 190), (120, 190, 220))   # el cian de siempre


def parse_session(text, package="com.stremio.one"):
    """Devuelve {'package','state','raw'} de la sesion de `package` (o la primera con
    reproduccion/pausa y metadatos). None si no hay ninguna."""
    sessions, cur = [], None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("package="):
            cur = {"package": line[8:], "state": None, "raw": None}
            sessions.append(cur)
        elif cur is not None and line.startswith("state=PlaybackState"):
            m = re.search(r"\{state=([A-Z_]+)\(", line)
            cur["state"] = m.group(1).lower() if m else None
        elif cur is not None and line.startswith("metadata:") and "description=" in line:
            cur["raw"] = line.split("description=", 1)[1]
    ok = [s for s in sessions if s["raw"] and s["state"] in ("playing", "paused", "buffering")]
    return next((s for s in ok if s["package"] == package), ok[0] if ok else None)


def clean_title(raw):
    """'Serie, S03E08 - Capitulo, null' -> ('Serie', True); 'Pelicula, null' -> ('Pelicula', False)."""
    parts = [p.strip() for p in raw.split(", ")]
    while parts and parts[-1] in ("null", ""):
        parts.pop()
    s = ", ".join(parts)
    m = EPISODE.match(s)
    return (m.group("name"), True) if m else (s, False)


def _norm(s): return re.sub(r"[^a-z0-9]", "", s.casefold())


def _json(url, fetch): return json.loads(fetch(url))


def lookup(name, is_episode, fetch):
    """Busca en Cinemeta. Devuelve (tipo, meta) con la coincidencia exacta o el primer resultado."""
    kinds = ("series", "movie") if is_episode else ("movie", "series")
    first = None
    for kind in kinds:
        url = f"{CINEMETA}/catalog/{kind}/top/search={urllib.parse.quote(name)}.json"
        for m in _json(url, fetch).get("metas", [])[:5]:
            if _norm(m.get("name", "")) == _norm(name):
                return kind, m
            first = first or (kind, m)
    return first


def genres_of(kind, imdb, fetch):
    try:
        return _json(f"{CINEMETA}/meta/{kind}/{imdb}.json", fetch).get("meta", {}).get("genres") or []
    except Exception:
        return []


def palette_from_image(data, lift=0.35):
    """3 colores (oscuro, medio, claro) de un poster: los mas extensos y vivos."""
    from PIL import Image
    im = Image.open(io.BytesIO(data)).convert("RGB")
    im.thumbnail((100, 150))
    q = im.quantize(colors=8, method=Image.Quantize.MEDIANCUT)
    pal, total, cands = q.getpalette()[:24], im.width * im.height, []
    for count, idx in q.getcolors():
        h, s, v = colorsys.rgb_to_hsv(*(c / 255 for c in pal[idx * 3:idx * 3 + 3]))
        cands.append(((count / total) ** 0.5 * s * v, h, s, v))   # area (suavizada) x viveza
    top = sorted(cands, reverse=True)[:3]
    while len(top) < 3:                                           # imagen casi monocolor
        _, h, s, v = top[0]
        top.append((0, h, s, min(1.0, v * (1.3 if len(top) == 1 else 0.7))))
    out = []
    for _, h, s, v in sorted(top, key=lambda c: c[3]):            # de menos a mas luminoso
        s = max(s, 0.45)
        v = lift + (1 - lift) * v                                 # evita colores casi negros
        out.append(tuple(round(c * 255) for c in colorsys.hsv_to_rgb(h, s, v)))
    return out


def genre_palette(genres):
    for g, colors in GENRE_COLORS:
        if g in (genres or []):
            return list(colors)
    return list(DEFAULT_COLORS)


def hexs(palette): return ["#%02x%02x%02x" % tuple(c) for c in palette]


class HAClient:
    """Acceso minimo a la API de HA a traves del proxy del Supervisor."""

    def __init__(self, base=None, token=None):
        self.base = base or os.environ.get("HA_API_BASE", "http://supervisor/core/api")
        self.token = token or os.environ.get("SUPERVISOR_TOKEN") or os.environ.get("HA_TOKEN", "")

    def _req(self, method, path, body=None):
        req = urllib.request.Request(
            self.base + path, method=method, data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)

    def adb(self, entity, command=ADB_CMD):
        self._req("POST", "/services/androidtv/adb_command", {"entity_id": entity, "command": command})
        return self._req("GET", "/states/" + entity)["attributes"].get("adb_response") or ""

    def set_state(self, entity, state, attrs):
        self._req("POST", "/states/" + entity, {"state": state, "attributes": attrs})


def http_fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "wled-sound-bridge/0.2"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read()


class NowPlaying(threading.Thread):
    """Consulta periodicamente (solo si `active`) y deja titulo, estado y paleta."""

    def __init__(self, entity, package="com.stremio.one", interval=15.0, cache_path=None,
                 ha=None, fetch=http_fetch, publish="sensor.tele_now_playing", log=print):
        super().__init__(daemon=True)
        self.entity, self.package, self.interval = entity, package, interval
        self.ha, self.fetch, self.publish_entity, self.log = ha or HAClient(), fetch, publish, log
        self.active = threading.Event()
        self.state, self.title, self.palette, self.genres = "none", "", list(DEFAULT_COLORS), []
        self.cache_path = cache_path
        self.cache = self._load()
        self._published = None

    def _load(self):
        try:
            return json.load(open(self.cache_path)) if self.cache_path else {}
        except (OSError, ValueError):
            return {}

    def _save(self):
        if self.cache_path:
            try:
                json.dump(self.cache, open(self.cache_path, "w"))
            except OSError:
                pass

    def resolve(self, title, is_episode):
        """Paleta + generos de un titulo (con cache)."""
        key = _norm(title)
        if key in self.cache:
            return self.cache[key]
        entry = {"palette": list(DEFAULT_COLORS), "genres": [], "source": "default"}
        try:
            found = lookup(title, is_episode, self.fetch)
            if found:
                kind, meta = found
                entry["genres"] = genres_of(kind, meta.get("imdb_id") or meta.get("id"), self.fetch)
                entry["palette"], entry["source"] = genre_palette(entry["genres"]), "genre"
                if meta.get("poster"):
                    entry["palette"], entry["source"] = palette_from_image(self.fetch(meta["poster"])), "poster"
        except Exception as e:                                    # red o formato: se queda lo que haya
            self.log(f"palette: fallo buscando '{title}': {type(e).__name__}: {e}")
        self.cache[key] = entry
        self._save()
        return entry

    def poll(self):
        try:
            session = parse_session(self.ha.adb(self.entity), self.package)
        except Exception as e:
            self.log(f"now-playing: sin lectura ({type(e).__name__}: {e})")
            session = None
        if not session:
            self.state, self.title = "none", ""
        else:
            title, is_ep = clean_title(session["raw"])
            if title != self.title:
                entry = self.resolve(title, is_ep)
                self.palette = [tuple(c) for c in entry["palette"]]
                self.log(f"reproduciendo: '{title}' ({entry['source']}) paleta {hexs(self.palette)}")
                self.genres = entry["genres"]
            self.title, self.state = title, "paused" if session["state"] == "paused" else "playing"
        self._publish()

    def _publish(self):
        snap = (self.state, self.title, tuple(map(tuple, self.palette)))
        if snap == self._published or not self.publish_entity:
            return
        try:
            self.ha.set_state(self.publish_entity, self.state, {
                "friendly_name": "Tele reproduciendo", "title": self.title,
                "palette": hexs(self.palette), "genres": getattr(self, "genres", [])})
            self._published = snap
        except Exception as e:
            self.log(f"now-playing: no pude publicar ({type(e).__name__})")

    def run(self):
        while True:
            if self.active.is_set():
                self.poll()
            time.sleep(self.interval)
