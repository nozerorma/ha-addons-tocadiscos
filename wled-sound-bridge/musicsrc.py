"""Que musica suena (Music Assistant, Spotify...) y los colores de su caratula. Stdlib + Pillow."""
import threading
import time

from nowplaying import DEFAULT_COLORS, HAClient, ensure_visible, palette_from_image

EXCLUDE = ("chromecast", "samsung", "tv", "adb")      # reproductores que no son de musica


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
            "picture": a.get("entity_picture") or ""}


class MusicSource(threading.Thread):
    """Consulta a HA (solo si esta activo) y deja `playing`, `title` y `palette` (de la caratula)."""

    def __init__(self, ha=None, interval=5.0, exclude=EXCLUDE, default=None, log=print):
        super().__init__(daemon=True)
        self.ha, self.interval, self.exclude, self.log = ha or HAClient(), interval, exclude, log
        self.active, self.wake = threading.Event(), threading.Event()
        self.playing, self.title = False, ""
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
            p = pick_player(self.ha.states(), self.exclude)
        except Exception as e:
            self.log(f"musica: sin lectura de HA ({type(e).__name__})")
            return
        if not p:
            self.playing = False
            return
        key = (p["title"], p["artist"])
        if key not in self.cache and p["picture"]:
            try:
                self.cache[key] = ensure_visible(palette_from_image(self.ha.picture(p["picture"])))
            except Exception as e:                        # sin caratula usable: se queda la paleta anterior
                self.log(f"musica: caratula no disponible ({type(e).__name__})")
        self._palette = list(self.cache[key]) if key in self.cache else None
        if key != self._last_key:
            self._last_key = key
            self.log(f"musica: '{p['title']}' - {p['artist']} ({p['entity']}), paleta {self.palette}")
        self.title, self.playing = key[0], True

    def run(self):
        while True:
            self.wake.wait(self.interval)
            self.wake.clear()
            if self.active.is_set():
                self.poll()
            else:
                self.playing = False
