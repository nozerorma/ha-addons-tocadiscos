"""Modo futbol: tonos verdes (preset Fut) cuando se ve el partido, a mano o por calendario.

Dos fuentes, cualquiera activa el tono:
  - interruptor de HA (`input_boolean.tele_futbol`): "estoy viendo futbol", sin mirar nada mas;
  - calendario de HA (`calendar.real_madrid`): hay partido en curso (de 10 min antes del inicio a 25 min
    despues del fin previsto) Y una app de futbol (Movistar, DAZN) esta reproduciendo.
Publica sensor.tele_futbol (on/off y motivo). Solo stdlib.
"""
import colorsys
import datetime as dt
import threading
import time

from animals import fetch_presets
from tone import preset_colors

DEFAULT_APPS = ("com.movistarplus.androidtv", "com.dazn")
FALLBACK = ((0, 70, 10), (20, 180, 40), (190, 255, 190))         # verde cesped, con acento claro


def football_palette(presets, name="Fut"):
    """[oscuro, principal, claro] en verde, con el matiz del preset `name` de la tira (o verde por defecto)."""
    cols = preset_colors(presets, name)
    if not cols:
        return [tuple(c) for c in FALLBACK]
    r, g, b = max(cols, key=lambda c: max(c))
    h, s, _ = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
    s = max(s, 0.85)
    rgb = lambda s_, v: tuple(round(x * 255) for x in colorsys.hsv_to_rgb(h, s_, v))
    return [rgb(1.0, 0.35), rgb(s, 0.75), rgb(0.35, 1.0)]


def football_active(on, apps_playing, app, apps=DEFAULT_APPS, manual=False):
    """Tono de futbol activo: a mano (con algo reproduciendose) o por calendario con una app de futbol sonando."""
    return bool(apps_playing and (manual or (on and app in apps)))


class FootballWatcher(threading.Thread):
    """Mantiene `manual` (interruptor) y `live` (partido en curso segun calendario) y publica sensor.tele_futbol."""

    def __init__(self, ha, calendars=("calendar.real_madrid",), boolean="input_boolean.tele_futbol", host=None,
                 cache_path=None, pre=600, post=1500, interval=30.0, presets_ttl=600.0, publish="sensor.tele_futbol",
                 fetch=fetch_presets, log=print):
        super().__init__(daemon=True)
        self.ha, self.calendars, self.boolean, self.host, self.cache_path = ha, list(calendars), boolean, host, cache_path
        self.pre, self.post, self.interval, self.presets_ttl, self.publish_entity = pre, post, interval, presets_ttl, publish
        self.fetch, self.log = fetch, log
        self.manual, self.live, self.match = False, False, ""
        self._palette, self._presets_t, self._published = [tuple(c) for c in FALLBACK], -1e9, None

    def palette(self): return list(self._palette)

    @property
    def on(self): return self.manual or self.live

    def _live_match(self, now):
        win = dict(start=(now - dt.timedelta(seconds=self.post + 7200)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                   end=(now + dt.timedelta(seconds=self.pre)).strftime("%Y-%m-%dT%H:%M:%SZ"))
        for cal in self.calendars:
            try:
                events = self.ha.calendar_events(cal, win["start"], win["end"])
            except Exception:
                continue
            for e in events:
                s, f = e["start"].get("dateTime"), e["end"].get("dateTime")
                if not (s and f):
                    continue                            # eventos de dia completo no cuentan
                s, f = dt.datetime.fromisoformat(s), dt.datetime.fromisoformat(f)
                if s - dt.timedelta(seconds=self.pre) <= now <= f + dt.timedelta(seconds=self.post):
                    return e.get("summary", "")
        return ""

    def refresh(self, now=None, mono=None):
        now = now or dt.datetime.now(dt.timezone.utc)
        mono = time.monotonic() if mono is None else mono
        try:
            self.manual = bool(self.boolean) and self.ha.state(self.boolean) == "on"
        except Exception:
            pass
        self.match = self._live_match(now)
        self.live = bool(self.match)
        if self.host and mono - self._presets_t >= self.presets_ttl:
            try:
                self._palette, self._presets_t = football_palette(self.fetch(self.host, self.cache_path)), mono
            except Exception as e:
                self.log(f"futbol: no pude leer los presets de {self.host} ({type(e).__name__})")
        snap = (self.on, self.manual, self.match)
        if snap != self._published and self.publish_entity:
            try:
                self.ha.set_state(self.publish_entity, "on" if self.on else "off", {
                    "friendly_name": "Tele futbol", "motivo": "manual" if self.manual else ("calendario" if self.live else ""),
                    "partido": self.match})
                self._published = snap
                self.log(f"futbol: {'on' if self.on else 'off'} (manual={self.manual}, partido='{self.match}')")
            except Exception as e:
                self.log(f"futbol: no pude publicar ({type(e).__name__})")

    def run(self):
        while True:
            self.refresh()
            time.sleep(self.interval)
