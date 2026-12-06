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
# Sesiones multimedia + app en primer plano + su uid + estado de las pistas de audio (para apps sin sesion, p. ej. Movistar)
ADB_CMD = ("dumpsys media_session | grep -E 'package=|state=PlaybackState|metadata:'; echo ===FG===; "
           "FG=$(dumpsys activity activities | grep topResumedActivity | head -1 | sed -E 's/.* u0 ([^/ ]+)\\/.*/\\1/'); echo FG=$FG; "
           "pm list packages -U $FG | head -3; "
           "dumpsys audio | grep -o -E 'u/pid:[0-9]+/[0-9]+ state:[a-z]+'")
EPISODE = re.compile(r"^(?P<name>.+?),\s*S\d+E\d+(?:\s*-.*)?$")
EPISODE_LIKE = re.compile(r"(S\d+\s*E\d+|T\d+\s*E\d+|\bE\d+\b|temporada|season|episod|cap[i\u00ed]tulo)", re.I)
BLOCKED = ("com.google.android.bluetooth", "com.google.android.googlequicksearchbox",
           "com.google.android.apps.tv.launcherx", "com.android.")          # sesiones que no son contenido
MUSIC_PACKAGES = ("com.spotify.tv.android", "com.spotify.music", "com.google.android.apps.youtube.music",
                  "deezer.android.tv", "com.amazon.mp3", "com.apple.android.music")

# Paletas por genero: (oscuro, medio, claro). Orden = prioridad cuando hay varios generos.
GENRE_COLORS = (
    ("Horror", ((70, 8, 10), (150, 20, 25), (230, 70, 50))),
    ("Sci-Fi", ((10, 30, 90), (20, 110, 200), (120, 220, 255))),
    ("Fantasy", ((60, 30, 10), (190, 110, 30), (240, 200, 110))),
    ("Thriller", ((12, 28, 60), (40, 90, 150), (150, 190, 230))),
    ("Mystery", ((30, 20, 70), (80, 60, 160), (170, 150, 230))),
    ("Crime", ((50, 30, 10), (150, 90, 30), (230, 170, 90))),
    ("War", ((40, 45, 20), (110, 120, 50), (200, 200, 120))),
    ("Western", ((90, 40, 10), (190, 110, 40), (250, 200, 120))),
    ("Action", ((90, 20, 10), (220, 80, 20), (255, 190, 60))),
    ("Adventure", ((10, 60, 50), (30, 150, 110), (200, 230, 140))),
    ("Animation", ((60, 40, 140), (230, 90, 160), (250, 220, 80))),
    ("Comedy", ((180, 90, 10), (240, 170, 30), (255, 230, 120))),
    ("Romance", ((100, 20, 60), (210, 70, 110), (255, 170, 170))),
    ("Family", ((40, 80, 160), (240, 160, 60), (255, 230, 150))),
    ("Music", ((70, 10, 90), (200, 40, 150), (255, 150, 60))),
    ("History", ((60, 40, 20), (150, 110, 60), (230, 200, 150))),
    ("Documentary", ((10, 60, 70), (40, 130, 130), (180, 220, 200))),
    ("Drama", ((50, 40, 70), (120, 100, 150), (220, 200, 210))),
)
DEFAULT_COLORS = ((20, 70, 100), (60, 140, 190), (120, 190, 220))   # el cian de siempre


def parse_session(text, package="com.stremio.one", prefer=None):
    """Sesion multimedia a usar. Con `package` concreto, la de esa app (o la primera valida); con ""/"auto",
    la de `prefer` (app en primer plano) si existe, luego las que estan reproduciendo, ignorando BLOCKED.
    Devuelve {'package','state','raw'} o None."""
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
    if package and package != "auto":
        return next((s for s in ok if s["package"] == package), ok[0] if ok else None)
    ok = [s for s in ok if not s["package"].startswith(BLOCKED)]
    ok.sort(key=lambda s: (s["package"] != prefer, s["state"] != "playing"))     # estable: conserva el orden original
    return ok[0] if ok else None


def parse_audio(text):
    """(app en primer plano, 'playing'|'paused'|None) a partir de la salida de ADB_CMD: la app tiene una pista de audio
    en 'started' (reproduce) o 'paused'. Sirve para apps que no publican sesion multimedia."""
    fg = uid = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("FG=") and len(line) > 3:
            fg = line[3:]
        m = re.match(r"package:(\S+)\s+uid:(\d+)", line)
        if m and m.group(1) == fg:
            uid = m.group(2)
    if not fg:
        return None, None
    states = set(re.findall(r"u/pid:%s/\d+ state:([a-z]+)" % re.escape(uid), text)) if uid else set()
    return fg, ("playing" if "started" in states else "paused" if "paused" in states else None)


def clean_title(raw):
    """'Serie, S03E08 - Capitulo, null' -> ('Serie', True); 'Pelicula, null' -> ('Pelicula', False).
    Es episodio si el segundo trozo parece de temporada/episodio (S01E02, T1 E3, Temporada...)."""
    parts = [p.strip() for p in raw.split(", ")]
    while parts and parts[-1] in ("null", ""):
        parts.pop()
    if len(parts) >= 2 and EPISODE_LIKE.search(parts[1]):
        return parts[0], True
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


def match_genre(genres):
    """Paleta del genero de mayor prioridad presente, o None."""
    for g, colors in GENRE_COLORS:
        if g in (genres or []):
            return list(colors)
    return None


def genre_palette(genres):
    return match_genre(genres) or list(DEFAULT_COLORS)


def blend(a, b, w):
    """Mezcla dos paletas color a color: w de `a` y 1-w de `b`."""
    return [tuple(round(x * w + y * (1 - w)) for x, y in zip(ca, cb)) for ca, cb in zip(a, b)]


def ensure_visible(palette, vmin=0.35):
    """Sube el brillo (V) de los colores casi negros: con el brillo general de la tira serian invisibles."""
    out = []
    for c in palette:
        h, s, v = colorsys.rgb_to_hsv(*(x / 255 for x in c))
        out.append(tuple(round(x * 255) for x in colorsys.hsv_to_rgb(h, s, max(v, vmin))))
    return out


def final_palette(entry, genre_weight):
    """Genero y poster mezclados (`genre_weight` pesa el genero); lo que exista si falta uno."""
    g, poster = match_genre(entry.get("genres")), entry.get("poster")
    pal = blend(g, poster, genre_weight) if g and poster else g or poster or list(DEFAULT_COLORS)
    return ensure_visible(pal)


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

    def states(self):
        return self._req("GET", "/states")

    def state(self, entity):
        return self._req("GET", "/states/" + entity)["state"]

    def attr(self, entity, name):
        return self._req("GET", "/states/" + entity)["attributes"].get(name)

    def calendar_events(self, entity, start, end):
        return self._req("GET", f"/calendars/{entity}?start={start}&end={end}")

    def call_service(self, domain, service, data):
        return self._req("POST", f"/services/{domain}/{service}", data)

    def picture(self, path):
        """Bytes de una caratula: URL absoluta (CDN) o ruta relativa de HA (con autenticacion)."""
        if path.startswith("http"):
            return http_fetch(path)
        root = self.base[:-4] if self.base.endswith("/api") else self.base
        req = urllib.request.Request(root + path, headers={"Authorization": "Bearer " + self.token})
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.read()


def http_fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "wled-sound-bridge/0.2"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read()


class NowPlaying(threading.Thread):
    """Consulta la sesion multimedia (solo si esta activo) y deja titulo, estado y paleta."""

    def __init__(self, entity, package="", interval=15.0, cache_path=None, foreground=None,
                 ha=None, fetch=http_fetch, publish="sensor.tele_now_playing",
                 genre_weight=0.7, on_not_playing=None, default=None, log=print):
        super().__init__(daemon=True)
        self.entity, self.package, self.interval, self.foreground = entity, package, interval, foreground
        self.is_music, self.app = False, ""
        self.ha, self.fetch, self.publish_entity, self.log = ha or HAClient(), fetch, publish, log
        self.genre_weight, self.on_not_playing = genre_weight, on_not_playing
        self.active, self.wake = threading.Event(), threading.Event()
        self.state, self.title, self.genres = "none", "", []
        self._palette, self.default = None, default or (lambda: list(DEFAULT_COLORS))   # None = tono del dia
        self.cache_path, self.cache = cache_path, {}
        self.cache = self._load()
        self._published = self._last_state = None

    @property
    def palette(self):
        """Paleta del titulo (genero + poster) o, si no hay datos, la por defecto (tono del dia)."""
        return list(self._palette) if self._palette else list(self.default())

    def set_active(self, on):
        """Activa (consulta enseguida) o desactiva; al desactivar el hilo publica 'none'."""
        (self.active.set if on else self.active.clear)()
        self.wake.set()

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
        """{'poster': paleta|None, 'genres': [...]} de un titulo (con cache)."""
        key = _norm(title)
        if key in self.cache and "poster" in self.cache[key]:
            return self.cache[key]
        entry = {"poster": None, "genres": []}
        try:
            found = lookup(title, is_episode, self.fetch)
            if found:
                kind, meta = found
                entry["genres"] = genres_of(kind, meta.get("imdb_id") or meta.get("id"), self.fetch)
                if meta.get("poster"):
                    entry["poster"] = palette_from_image(self.fetch(meta["poster"]))
        except Exception as e:                                    # red o formato: se queda lo que haya
            self.log(f"palette: fallo buscando '{title}': {type(e).__name__}: {e}")
        self.cache[key] = entry
        self._save()
        return entry

    def poll(self):
        text = ""
        try:
            text = self.ha.adb(self.entity)
        except Exception as e:
            self.log(f"now-playing: sin lectura ({type(e).__name__}: {e})")
        fg, audio = parse_audio(text)         # app en primer plano segun ADB (fiable) y su audio
        prefer = fg
        if not prefer and self.foreground:    # respaldo: la que diga HA (puede estar desfasada)
            try:
                prefer = self.ha.attr(self.foreground, "app_id")
            except Exception:
                prefer = None
        try:
            session = parse_session(text, self.package, prefer)
        except Exception as e:
            self.log(f"now-playing: sin lectura ({type(e).__name__}: {e})")
            session = None
        # La app en primer plano manda: si reproduce audio y no es la dueña de la sesion elegida (p. ej. una pausa de
        # Spotify en segundo plano), se usa su audio aunque no tenga sesion ni titulo.
        fg_audio = bool(fg and audio == "playing" and (not session or session["package"] != fg))
        if fg_audio or (not session and audio):  # reproduce pero sin sesion ni titulo: sin paleta propia -> tono del dia
            if self.title or self._palette:
                self.log(f"reproduciendo en {fg} sin sesion multimedia (sin titulo): tono del dia")
            self.state, self.title, self._palette, self.genres = audio, "", None, []
            self.is_music, self.app = False, fg
        elif not session:
            self.state, self.title, self.is_music, self.app = "none", "", False, ""
        else:
            title, is_ep = clean_title(session["raw"])
            self.is_music, self.app = session["package"] in MUSIC_PACKAGES, session["package"]
            if title != self.title:
                entry = {"poster": None, "genres": []} if self.is_music else self.resolve(title, is_ep)   # canciones: sin Cinemeta
                self.genres = entry["genres"]
                has = bool(match_genre(entry.get("genres")) or entry.get("poster"))
                self._palette = [tuple(c) for c in final_palette(entry, self.genre_weight)] if has else None
                self.log(f"reproduciendo: '{title}' generos {self.genres} paleta {hexs(self.palette)}")
            self.title, self.state = title, "paused" if session["state"] == "paused" else "playing"
        self._after_state()

    def _after_state(self):
        """Antes de publicar un estado nuevo distinto de 'playing' se avisa (sacar WLED del modo en vivo)."""
        if self.state != self._last_state and self.state != "playing" and self.on_not_playing:
            try:
                self.on_not_playing()
            except Exception as e:
                self.log(f"now-playing: on_not_playing fallo ({type(e).__name__})")
        self._last_state = self.state
        self._publish()

    def _publish(self):
        snap = (self.state, self.title, tuple(map(tuple, self.palette)))
        if snap == self._published or not self.publish_entity:
            return
        try:
            self.ha.set_state(self.publish_entity, self.state, {
                "friendly_name": "Tele reproduciendo", "title": self.title, "app": self.app,
                "palette": hexs(self.palette), "genres": self.genres})
            self._published = snap
        except Exception as e:
            self.log(f"now-playing: no pude publicar ({type(e).__name__})")

    def run(self):
        while True:
            self.wake.wait(self.interval)
            self.wake.clear()
            if self.active.is_set():
                self.poll()
            elif self.state != "none":                           # se cerro la compuerta: nada en curso
                self.state, self.title = "none", ""
                self._after_state()
