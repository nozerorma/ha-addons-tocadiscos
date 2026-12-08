"""Tono del dia: colores del preset de la fase solar (Dusk, Night...) de la tira de la tele.

Es el color por defecto cuando no hay paleta de titulo o de caratula. Se lee de los presets de la
propia tira (una sola fuente de verdad) y se publica en sensor.tele_tono para que el resolutor de
HA pueda aplicar los mismos colores al preset Tele Gravcenter. Solo stdlib (+ Pillow via nowplaying).
"""
import threading
import time

from animals import fetch_presets
from nowplaying import DEFAULT_COLORS, ensure_visible, hexs

PHASE_PRESET = {"dawn": "Dawn", "day": "Day", "dusk": "Dusk", "night": "Night"}   # fase solar -> nombre del preset
FALLBACK_PRESET = "Night"


def _lum(c): return 0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2]


def preset_colors(presets, name):
    """Los 3 colores del primer segmento del preset llamado `name`, o None."""
    for p in (presets or {}).values():
        if isinstance(p, dict) and p.get("n") == name:
            seg = p.get("seg")
            seg = seg[0] if isinstance(seg, list) and seg else seg
            if isinstance(seg, dict) and seg.get("col"):
                return [tuple(c) for c in seg["col"][:3]]
    return None


def tone_palette(cols):
    """Colores del preset -> degradado de oscuro a claro, con los casi negros levantados.
    Si los dos mas oscuros quedan casi iguales (p. ej. Night: azul casi negro x2), el color medio,
    que es el principal de la barra, se toma entre el oscuro y el claro para que no se pierda."""
    p = ensure_visible(sorted(cols, key=_lum))
    if _lum(p[1]) < 0.5 * _lum(p[2]):
        p[1] = tuple(round(p[0][i] + (p[2][i] - p[0][i]) * 0.55) for i in range(3))
    return p


class PhaseTone(threading.Thread):
    """Mantiene el tono de la fase actual (`palette()`) y lo publica en `publish`."""

    def __init__(self, ha, host, cache_path=None, interval=60.0, presets_ttl=600.0,
                 phase_entity="sensor.fase_solar", publish="sensor.tele_tono", fetch=fetch_presets, log=print):
        super().__init__(daemon=True)
        self.ha, self.host, self.cache_path, self.interval = ha, host, cache_path, interval
        self.presets_ttl, self.phase_entity, self.publish_entity = presets_ttl, phase_entity, publish
        self.fetch, self.log = fetch, log
        self.phase, self.raw, self._palette = "", None, [tuple(c) for c in DEFAULT_COLORS]
        self._presets, self._presets_t, self._published = None, -1e9, None

    def palette(self): return list(self._palette)

    def preset_id(self):
        """Id del preset de WLED de la fase actual (o el de reserva); None si aun no hay presets."""
        for name in (PHASE_PRESET.get(self.phase, FALLBACK_PRESET), FALLBACK_PRESET):
            for k, p in (self._presets or {}).items():
                if isinstance(p, dict) and p.get("n") == name and str(k).isdigit():
                    return int(k)
        return None

    def refresh(self, now=None):
        now = time.monotonic() if now is None else now
        try:
            phase = self.ha.state(self.phase_entity)
        except Exception:
            return
        if now - self._presets_t >= self.presets_ttl:
            try:
                self._presets, self._presets_t = self.fetch(self.host, self.cache_path), now
            except Exception as e:
                self.log(f"tono: no pude leer los presets de {self.host} ({type(e).__name__})")
        cols = (preset_colors(self._presets, PHASE_PRESET.get(phase, FALLBACK_PRESET))
                or preset_colors(self._presets, FALLBACK_PRESET))
        if not cols:
            return
        self.phase, self.raw, self._palette = phase, cols, tone_palette(cols)
        snap = (phase, tuple(cols))
        if snap != self._published and self.publish_entity:
            try:
                self.ha.set_state(self.publish_entity, phase, {
                    "friendly_name": "Tele tono del dia", "colores": [list(c) for c in cols],
                    "palette": hexs(self._palette)})
                self._published = snap
                self.log(f"tono: {phase} -> {hexs(self._palette)}")
            except Exception as e:
                self.log(f"tono: no pude publicar ({type(e).__name__})")

    def run(self):
        while True:
            self.refresh()
            time.sleep(self.interval)
