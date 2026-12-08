"""Que musica suena (Music Assistant, Spotify...) y los colores de su caratula. Stdlib + Pillow."""
import threading
import time

from nowplaying import DEFAULT_COLORS, HAClient, ensure_visible, palette_from_image

EXCLUDE = ("chromecast", "samsung", "tv", "adb")      # reproductores que no son de musica
VINYL_SWITCH = "switch.tocadiscos"                    # on cuando el vinilo suena (lo calcula HA)
VINYL_SENSORS = {"title": "sensor.vinyl_listener_vinyl_title", "artist": "sensor.vinyl_listener_vinyl_artist",
                 "art": "sensor.vinyl_listener_vinyl_album_art"}
_NO_DATA = ("", "unknown", "unavailable", "none", "idle", "n/a")


def pick_vinyl(states, switch=VINYL_SWITCH, sensors=VINYL_SENSORS):
    """Vinilo sonando: titulo, artista y caratula que identifico Vinyl Listener. None si no suena.
    Los datos anteriores al momento en que el tocadiscos se puso en marcha son de otro disco y se ignoran."""
    by = {e["entity_id"]: e for e in states}
    sw = by.get(switch)
    if not sw or sw["state"] != "on":
        return None

    def val(key):
        e = by.get(sensors[key])
        if not e or str(e["state"]).strip().lower() in _NO_DATA:
            return ""
        if (e.get("last_changed") or "") < (sw.get("last_changed") or ""):      # identificado antes de empezar: viejo
            return ""
        return str(e["state"])

    art = val("art")
    return {"entity": switch, "title": val("title"), "artist": val("artist"),
            "picture": art if art.startswith("http") else "", "vinyl": True}


def pick_player(states, exclude=EXCLUDE):
    """Primer reproductor de musica en 'playing' (no tele); prefiere los que traen caratula y titulo.
    Devuelve {'entity','title','artist','picture'} o None."""
    cands = []
    for e in states:
        i, a = e["entity_id"], e.get("attributes", {})
        if not i.startswith("media_player.") or e["state"] != "playing":
            continue
        if any(x in i for x in exclude) or a.get("device_class") == "tv":
            continue
        cands.append((bool(a.get("entity_picture")), bool(a.get("media_title")), e.get("last_changed") or "", i, a))
    if not cands:
        return None
    cands.sort(key=lambda c: (c[0], c[1], c[2]), reverse=True)     # con caratula, con titulo y el que empezo mas tarde
    _, _, _, i, a = cands[0]
    return {"entity": i, "title": a.get("media_title") or "", "artist": a.get("media_artist") or "",
            "picture": a.get("entity_picture") or "", "vinyl": False}


class MusicSource(threading.Thread):
    """Consulta a HA (solo si esta activo) y deja `playing`, `title` y `palette` (de la caratula)."""

    def __init__(self, ha=None, interval=5.0, exclude=EXCLUDE, default=None, log=print):
        super().__init__(daemon=True)
        self.ha, self.interval, self.exclude, self.log = ha or HAClient(), interval, exclude, log
        self.active, self.wake = threading.Event(), threading.Event()
        self.playing, self.title, self.vinyl = False, "", False
        self._palette, self.default = None, default or (lambda: list(DEFAULT_COLORS))   # None = tono del dia
        self.cache = {}                                   # (titulo, artista) -> paleta
        self._last_key = None

    @property
    def palette(self):
        """Paleta de la caratula, o la por defecto (tono del dia) si la cancion no tiene."""
        return list(self._palette) if self._palette else list(self.default())

    def set_active(self, on):
        (self.active.set if on else self.active.clear)()
        self.wake.set()

    def poll(self):
        try:
            states = self.ha.states()
            p = pick_vinyl(states) or pick_player(states, self.exclude)       # el vinilo manda sobre otros reproductores
        except Exception as e:
            self.log(f"musica: sin lectura de HA ({type(e).__name__})")
            return
        if not p:
            self.playing = self.vinyl = False
            return
        self.vinyl = p["vinyl"]
        key = (p["title"], p["artist"], p["picture"] if p["vinyl"] else "")
        if key not in self.cache and p["picture"]:
            try:
                self.cache[key] = ensure_visible(palette_from_image(self.ha.picture(p["picture"])))
            except Exception as e:                        # sin caratula usable: se queda la paleta anterior
                self.log(f"musica: caratula no disponible ({type(e).__name__})")
        self._palette = list(self.cache[key]) if key in self.cache else None
        if key != self._last_key:
            self._last_key = key
            self.log(f"musica: '{p['title']}' - {p['artist']} ({p['entity']}{', vinilo' if p['vinyl'] else ''}), "
                     f"paleta {self.palette}")
        self.title, self.playing = key[0], True

    def run(self):
        while True:
            self.wake.wait(self.interval)
            self.wake.clear()
            if self.active.is_set():
                self.poll()
            else:
                self.playing = self.vinyl = False
