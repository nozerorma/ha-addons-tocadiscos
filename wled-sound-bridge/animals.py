"""Modo Animals: sigue la playlist ANIMALS de WLED (dormitorio) como linea de tiempo de paletas.

La playlist (presets Pigs/Dogs/Sheep con 3 colores cada uno y su duracion) ya esta hecha para el
disco. Aqui se lee una vez (con cache) y se reproduce por reloj desde el arranque del modo, que
se dispara al sonar la primera cancion (Pigs on the Wing 1). Solo stdlib.
"""
import json
import math
import urllib.request


def _mix(a, b, t): return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))


def build_timeline(presets, playlist_id="100"):
    """Lista de (duracion_s, transicion_s, [c1, c2, c3]) segun la playlist de WLED. Duraciones en decimas."""
    pl = presets[str(playlist_id)]["playlist"]
    items = []
    for i, ps in enumerate(pl["ps"]):
        seg = presets[str(ps)]["seg"]
        seg = seg[0] if isinstance(seg, list) else seg
        dur = pl["dur"][i] / 10.0
        tr = (pl.get("transition") or [0] * len(pl["ps"]))[i] / 10.0
        items.append((dur, tr, [tuple(c) for c in seg["col"][:3]]))
    return items


class Timeline:
    """Paleta en cada instante t (s desde el inicio), con fundido al entrar en cada preset."""

    def __init__(self, items):
        self.items, self.starts, acc = items, [], 0.0
        for dur, _, _ in items:
            self.starts.append(acc)
            acc += dur
        self.total = acc

    def done(self, t): return t >= self.total

    def palette_at(self, t):
        t = min(max(t, 0.0), self.total - 1e-6)
        i = max(k for k, s in enumerate(self.starts) if s <= t)
        dur, tr, cols = self.items[i]
        if i > 0 and tr > 0 and t - self.starts[i] < tr:
            f = (t - self.starts[i]) / tr
            f = f * f * (3 - 2 * f)                           # suavizado
            prev = self.items[i - 1][2]
            return [_mix(a, b, f) for a, b in zip(prev, cols)]
        return list(cols)


def fetch_presets(host, cache_path=None, timeout=8):
    """presets.json de WLED; si no responde, la ultima copia en cache."""
    try:
        with urllib.request.urlopen(f"http://{host}/presets.json", timeout=timeout) as r:
            data = json.load(r)
        if cache_path:
            json.dump(data, open(cache_path, "w"))
        return data
    except Exception:
        if cache_path:
            return json.load(open(cache_path))
        raise
