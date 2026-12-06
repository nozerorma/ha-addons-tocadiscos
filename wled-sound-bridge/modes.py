"""Modos visuales de la tira de la tele: hoguera y musica. Solo stdlib.

Geometria (indices fisicos, ver wled_sound_bridge.py):
  Right 0-13 sube | Top 15-43 dcha->izda | Left 45-58 baja | Bottom1 60-88 izda->dcha
  Bottom2 90-119 dcha->izda (segunda fila, encima de Bottom1)
Cada funcion devuelve {led: (r, g, b)}; el resto de LEDs queda apagado.
"""
import math
import random

BOTTOM1 = [(60 + k, k / 28) for k in range(29)]            # (led, x 0..1 de izda a dcha)
BOTTOM2 = [(90 + k, 1 - k / 29) for k in range(30)]
TOP = [(15 + k, 1 - k / 28) for k in range(29)]
RIGHT = [(j, j) for j in range(14)]                        # (led, altura desde abajo 0..13)
LEFT = [(45 + j, 13 - j) for j in range(14)]


def _clamp(v, lo=0.0, hi=1.0): return min(max(v, lo), hi)


def _mix(c0, c1, t): return tuple(c0[i] + (c1[i] - c0[i]) * t for i in range(3))


# ---------------------------------------------------------------- hoguera
FIRE_COLORS = ((0, 0, 0), (110, 8, 0), (230, 60, 0), (255, 150, 10), (255, 220, 90))   # calor 0..1


def heat_color(h):
    """Calor 0..1 -> color de llama (negro, rojo, naranja, amarillo)."""
    t = _clamp(h) * (len(FIRE_COLORS) - 1)
    i = min(int(t), len(FIRE_COLORS) - 2)
    return _mix(FIRE_COLORS[i], FIRE_COLORS[i + 1], t - i)


class Fire:
    """Hoguera en las tres tiras horizontales: columnas de calor que suben (tipo Fire2012).
    Bottom1 es la base, Bottom2 el cuerpo de la llama y Top las brasas/chispas altas.
    `speed` escala los pasos de simulacion por segundo (1 = 30/s) y `smooth` es la constante de
    tiempo (s) con que el color mostrado sigue al calor simulado: juntos dan una llama lenta."""

    CELLS = 12
    SAMPLE = (0, 3, 10)                      # celda que lee cada fila: Bottom1, Bottom2, Top

    def __init__(self, width=30, cooling=0.22, sparking=0.65, seed=None, speed=0.4, smooth=0.5):
        self.w, self.cooling, self.sparking = width, cooling, sparking
        self.speed, self.smooth = speed, smooth
        self.rng = random.Random(seed)
        self.heat = [[0.0] * self.CELLS for _ in range(width)]
        self.shown = [[0.0] * self.CELLS for _ in range(width)]
        self._acc = 0.0

    def _sim(self):
        for col in self.heat:
            for i in range(self.CELLS):      # enfriamiento aleatorio
                col[i] = max(0.0, col[i] - self.rng.random() * self.cooling)
            for i in range(self.CELLS - 1, 1, -1):          # el calor sube y se difunde
                col[i] = (col[i - 1] + col[i - 2] + col[i - 2]) / 3.0
            if self.rng.random() < self.sparking:           # chispa en la base
                j = self.rng.randrange(0, 3)
                col[j] = min(1.0, col[j] + 0.5 + self.rng.random() * 0.5)

    def step(self, dt):
        self._acc += dt * 30.0 * self.speed
        while self._acc >= 1.0:
            self._acc -= 1.0
            self._sim()
        k = 1.0 - math.exp(-dt / self.smooth) if self.smooth > 0 else 1.0
        for col, sh in zip(self.heat, self.shown):
            for i in range(self.CELLS):
                sh[i] += (col[i] - sh[i]) * k

    def frame(self):
        out = {}
        for rows, cell in zip((BOTTOM1, BOTTOM2, TOP), self.SAMPLE):
            for led, x in rows:
                out[led] = heat_color(self.shown[min(self.w - 1, round(x * (self.w - 1)))][cell])
        return out


# ---------------------------------------------------------------- musica
class Bands:
    """Barras laterales a partir del FFT del ESP32 (izquierda = graves, derecha = agudos).
    Cada banda se normaliza con su propio maximo. Si una banda esta saturada (clavada
    arriba, como ocurria con ganancia alta) se usa el volumen general para ese lado."""

    LOW, HIGH = (0, 1, 2, 3), (9, 10, 11, 12, 13, 14)

    def __init__(self, peak_decay=8.0):
        self.peak = [30.0, 30.0]
        self.peak_decay = peak_decay
        self.pegged = [0.0, 0.0]             # fraccion de tiempo reciente al maximo

    def update(self, fft, volume, dt):
        """Devuelve (izquierda, derecha) en 0..1."""
        vals = [sum(fft[i] for i in idx) / len(idx) for idx in (self.LOW, self.HIGH)]
        out = []
        for s in (0, 1):
            self.peak[s] = max(vals[s], self.peak[s] * math.exp(-dt / self.peak_decay), 30.0)
            r = _clamp(vals[s] / self.peak[s])
            hot = 1.0 if vals[s] >= 250 else 0.0
            self.pegged[s] += (hot - self.pegged[s]) * (1 - math.exp(-dt / 3.0))
            out.append(volume if self.pegged[s] > 0.8 else r)
        return tuple(out)


class Smoother:
    """Valor 0..1 con ataque y caida en segundos."""

    def __init__(self, attack, decay): self.attack, self.decay, self.v = attack, decay, 0.0

    def update(self, target, dt):
        tau = self.attack if target > self.v else self.decay
        self.v += (target - self.v) * (1 - math.exp(-dt / tau))
        return self.v


def render_music(center, left, right, palette, t, floor=0.04, softness=0.6):
    """Modo musica. `center`: nivel fluido; `left`/`right`: barras rapidas (0..1).
    El centro (Bottom1, Bottom2, Top) se llena de abajo arriba por filas con el color
    principal del album; los laterales son barras que suben con el color de acento."""
    main, accent = palette[1], palette[2]
    out = {}
    fill = center * 3.0                                    # 3 filas: cada una cubre 1 unidad
    for r, rows in enumerate((BOTTOM1, BOTTOM2, TOP)):
        a = max(_clamp((fill - r) / max(softness, 1e-6)), floor)
        base = _mix(main, accent, r / 2)                   # mas claro hacia arriba
        for led, x in rows:
            wave = 0.88 + 0.12 * math.sin(2 * math.pi * (1.3 * x - 0.25 * t + 0.2 * r))   # ondulacion fluida
            out[led] = tuple(c * a * wave for c in base)
    for side, level in ((RIGHT, right), (LEFT, left)):         # barras: solo de abajo (h=0) hacia arriba
        lit = level * 14
        for led, h in side:
            a = max(_clamp(lit - h), floor if h == 0 else 0.0)   # sin brillo base salvo el LED de abajo
            out[led] = tuple(c * a for c in _mix(main, accent, h / 13))
    return out


def to_frame(pixels, n_leds=120):
    """{led: (r, g, b)} -> bytes de n_leds*3 (LEDs sin entrada, negros)."""
    buf = bytearray(n_leds * 3)
    for led, (r, g, b) in pixels.items():
        buf[led * 3:led * 3 + 3] = bytes((int(_clamp(r, 0, 255)), int(_clamp(g, 0, 255)), int(_clamp(b, 0, 255))))
    return bytes(buf)
