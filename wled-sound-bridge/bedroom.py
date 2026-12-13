"""Tira del dormitorio por DDP: los mismos modos que la tele, sobre una sola linea de LEDs.

La tira (851 LEDs en una salida) no tiene una geometria conocida, asi que se trata como una linea:
posicion p = i/(N-1) desde el LED 0. Hoguera = brasas que respiran a lo largo; Musica/Animals = relleno
fluido desde el LED 0 con el color de la paleta y destello con los graves. Cada fotograma ocupa varios
paquetes DDP (WLED admite offset). Solo stdlib.
"""
import math
import random
import struct

from modes import _clamp, _mix, heat_color

N_LEDS = 851
DDP_MAX = 1440                                  # bytes de datos por paquete DDP


def ddp_chunks(data, seq, max_len=DDP_MAX):
    """Parte `data` en paquetes DDP con su offset; solo el ultimo lleva el flag push (0x41)."""
    out = []
    for off in range(0, len(data), max_len):
        part = data[off:off + max_len]
        flags = 0x41 if off + max_len >= len(data) else 0x40
        out.append(struct.pack("!BBBBLH", flags, seq & 0x0F or 1, 1, 1, off, len(part)) + part)
    return out


class EmberLine:
    """Brasas a lo largo de la linea: calor 1D que se difunde y chispea; lento y suave como la hoguera."""

    CELL = 4                                    # LEDs por celda de calor

    def __init__(self, n=N_LEDS, cooling=0.05, sparking=0.12, seed=None, speed=0.4, smooth=0.5):
        self.n, self.m = n, n // self.CELL + 1
        self.cooling, self.sparking, self.speed, self.smooth = cooling, sparking, speed, smooth
        self.rng = random.Random(seed)
        self.heat, self.shown, self._acc = [0.45] * self.m, [0.45] * self.m, 0.0

    def _sim(self):
        h = self.heat
        for i in range(self.m):
            h[i] = max(0.3, h[i] - self.rng.random() * self.cooling)    # nunca se apaga del todo: brasa tibia
        h[:] = [(h[max(i - 1, 0)] + 2 * h[i] + h[min(i + 1, self.m - 1)]) / 4.0 for i in range(self.m)]
        for _ in range(max(1, self.m // 40)):
            if self.rng.random() < self.sparking * 8:
                j = self.rng.randrange(self.m)
                h[j] = min(1.0, h[j] + 0.4 + self.rng.random() * 0.4)

    def step(self, dt):
        self._acc += dt * 30.0 * self.speed
        while self._acc >= 1.0:
            self._acc -= 1.0
            self._sim()
        k = 1.0 - math.exp(-dt / self.smooth) if self.smooth > 0 else 1.0
        for i in range(self.m):
            self.shown[i] += (self.heat[i] - self.shown[i]) * k

    def frame(self):
        out = bytearray(self.n * 3)
        for i in range(self.n):
            x = i / self.CELL
            a = min(int(x), self.m - 2)
            c = heat_color(self.shown[a] + (self.shown[a + 1] - self.shown[a]) * (x - a))
            out[i * 3:i * 3 + 3] = bytes(int(_clamp(v, 0, 255)) for v in c)
        return bytes(out)


def music_line(center, bass, palette, t, n=N_LEDS, floor=0.03, softness=0.08):
    """Relleno fluido desde el LED 0: `center` (0..1) decide hasta donde llega; el color pasa de
    palette[1] a palette[2] a lo largo; los graves (`bass`) dan un destello y una onda lenta lo hace fluir."""
    main, accent = palette[1], palette[2]
    out = bytearray(n * 3)
    for i in range(n):
        p = i / (n - 1)
        a = max(_clamp((center - p) / softness), floor)
        wave = 0.9 + 0.1 * math.sin(2 * math.pi * (6.0 * p - 0.25 * t))
        glow = 0.85 + 0.15 * bass * (1.0 - p)             # los graves se notan sobre todo cerca del inicio
        c = _mix(main, accent, p)
        out[i * 3:i * 3 + 3] = bytes(int(_clamp(v * a * wave * glow, 0, 255)) for v in c)
    return bytes(out)


def palette_from_frame(frame):
    """Paleta [oscuro, principal, claro] a partir del color medio de un fotograma RGB (modo Animals con video)."""
    px = [frame[i:i + 3] for i in range(0, len(frame) - 2, 3) if sum(frame[i:i + 3]) > 30]
    if not px:
        return [(20, 20, 30), (80, 80, 100), (160, 160, 200)]
    mean = tuple(sum(p[k] for p in px) / len(px) for k in range(3))
    return [_mix(mean, (0, 0, 0), 0.55), mean, _mix(mean, (255, 255, 255), 0.35)]


# ---- el cuadro: 10 filas de 85 LEDs en serpiente (la fila 0, arriba, empieza a la derecha; sobra 1 LED al final)
COLS, ROWS = 85, 10


def snake_index(r, x, cols=COLS):
    """LED fisico de la fila r (0 = arriba) y la columna x (0 = izquierda)."""
    return r * cols + (cols - 1 - x if r % 2 == 0 else x)


def grid_frame(pixels, n=N_LEDS, cols=COLS, rows=ROWS):
    """pixels[r][x] = (r, g, b) -> bytes de n LEDs en orden de serpiente (el LED sobrante queda negro)."""
    out = bytearray(n * 3)
    for r in range(rows):
        for x in range(cols):
            i = snake_index(r, x, cols)
            if i < n:
                out[i * 3:i * 3 + 3] = bytes(int(_clamp(v, 0, 255)) for v in pixels[r][x])
    return bytes(out)


class FireGrid:
    """Llamas que suben desde el horizonte del cuadro: las `hidden` filas de abajo quedan tapadas por la pintura."""

    def __init__(self, cols=COLS, rows=ROWS, hidden=3, cooling=0.4, sparking=0.6, speed=0.4, seed=None, smooth=0.4):
        self.cols, self.rows, self.hidden = cols, rows, hidden
        self.h = max(1, rows - hidden)                  # filas visibles; la celda 0 es la del horizonte
        self.cooling, self.sparking, self.speed, self.smooth = cooling, sparking, speed, smooth
        self.rng = random.Random(seed)
        self.heat = [[0.0] * self.h for _ in range(cols)]
        self.shown = [[0.0] * self.h for _ in range(cols)]
        self._acc = 0.0

    def _sim(self):
        for col in self.heat:
            for k in range(self.h):
                col[k] = max(0.0, col[k] - self.rng.random() * self.cooling)
            for k in range(self.h - 1, 1, -1):          # el calor sube y se difunde
                col[k] = (col[k - 1] + col[k - 2] + col[k - 2]) / 3.0
            if self.rng.random() < self.sparking:        # chispa en la base
                j = self.rng.randrange(0, min(2, self.h))
                col[j] = min(1.0, col[j] + 0.5 + self.rng.random() * 0.5)

    def step(self, dt):
        self._acc += dt * 30.0 * self.speed
        while self._acc >= 1.0:
            self._acc -= 1.0
            self._sim()
        k = 1.0 - math.exp(-dt / self.smooth) if self.smooth > 0 else 1.0
        for x in range(self.cols):
            for j in range(self.h):
                self.shown[x][j] += (self.heat[x][j] - self.shown[x][j]) * k

    def frame(self):
        px = [[(0, 0, 0)] * self.cols for _ in range(self.rows)]
        for j in range(self.h):
            r = self.rows - 1 - self.hidden - j
            for x in range(self.cols):
                a = self.shown[max(x - 1, 0)][j] * 0.25 + self.shown[x][j] * 0.5 + self.shown[min(x + 1, self.cols - 1)][j] * 0.25
                px[r][x] = heat_color(a)                 # mezcla con los vecinos: llamas continuas y no columnas sueltas
        return grid_frame(px, cols=self.cols, rows=self.rows)


class Spectrum:
    """Ecualizador: `n` bandas del FFT, cada una normalizada con su propio maximo y suavizada (subida rapida, caida lenta)."""

    def __init__(self, n=16, attack=0.08, decay=0.35, peak_decay=8.0, floor_peak=30.0):
        self.n, self.attack, self.decay, self.peak_decay, self.floor_peak = n, attack, decay, peak_decay, floor_peak
        self.peak, self.levels = [floor_peak] * n, [0.0] * n

    def update(self, fft, dt):
        for i in range(self.n):
            v = float(fft[i])
            self.peak[i] = max(v, self.peak[i] * math.exp(-dt / self.peak_decay), self.floor_peak)
            target = _clamp(v / self.peak[i])
            tau = self.attack if target > self.levels[i] else self.decay
            self.levels[i] += (target - self.levels[i]) * (1 - math.exp(-dt / tau))
        return list(self.levels)


def music_grid(levels, palette, t, cols=COLS, rows=ROWS, hidden=3, floor=0.03, softness=0.8):
    """Barras de ecualizador que suben desde el horizonte del cuadro, interpolando entre bandas a lo ancho.
    El color pasa del principal al de acento con la altura."""
    main, accent = palette[1], palette[2]
    h, n = max(1, rows - hidden), len(levels)
    px = [[(0, 0, 0)] * cols for _ in range(rows)]
    for x in range(cols):
        pos = x / (cols - 1) * (n - 1)
        i = min(int(pos), n - 2)
        lv = levels[i] + (levels[i + 1] - levels[i]) * (pos - i)
        wave = 0.92 + 0.08 * math.sin(2 * math.pi * (2.0 * x / cols - 0.25 * t))
        for j in range(h):
            a = max(_clamp((lv * h - j) / softness), floor)
            c = _mix(main, accent, j / max(h - 1, 1))
            px[rows - 1 - hidden - j][x] = tuple(v * a * wave for v in c)
    return grid_frame(px, cols=cols, rows=rows)
