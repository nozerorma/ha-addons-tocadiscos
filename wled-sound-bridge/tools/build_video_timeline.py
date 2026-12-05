#!/usr/bin/env python3
"""Calcula la linea de tiempo de color por LED (ambilight) a partir de un video. Necesita ffmpeg y numpy.

Uso: python3 tools/build_video_timeline.py video.mp4 salida.anv [--fps 2]
El .anv resultante son colores derivados (no el video): copialo a /data del add-on, no lo subas al repo.
"""
import argparse
import os
import subprocess
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import modes as M                      # noqa: E402  geometria de la tira
import videotl                        # noqa: E402

W, H = 64, 36                          # resolucion de muestreo
DEPTH_X, DEPTH_Y, HALF = 0.22, 0.30, 0.04      # profundidad del borde y semi-ancho de cada LED


def region(side, pos):
    """(y0, y1, x0, x1) en pixeles del borde que mira cada LED."""
    if side == "top":       x0, x1, y0, y1 = pos - HALF, pos + HALF, 0, DEPTH_Y
    elif side == "bottom":  x0, x1, y0, y1 = pos - HALF, pos + HALF, 1 - DEPTH_Y, 1
    elif side == "right":   x0, x1, y0, y1 = 1 - DEPTH_X, 1, pos - HALF, pos + HALF
    else:                   x0, x1, y0, y1 = 0, DEPTH_X, pos - HALF, pos + HALF
    xi0, yi0 = max(0, int(x0 * W)), max(0, int(y0 * H))
    return yi0, min(H, max(yi0 + 1, int(np.ceil(y1 * H)))), xi0, min(W, max(xi0 + 1, int(np.ceil(x1 * W))))


def led_regions():
    r = {}
    for led, x in M.TOP: r[led] = region("top", x)
    for led, x in M.BOTTOM1 + M.BOTTOM2: r[led] = region("bottom", x)
    for led, h in M.RIGHT: r[led] = region("right", 1 - (h + 0.5) / 14)
    for led, h in M.LEFT: r[led] = region("left", 1 - (h + 0.5) / 14)
    return r


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("video"); ap.add_argument("out"); ap.add_argument("--fps", type=float, default=2.0)
    a = ap.parse_args()
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", a.video, "-an", "-vf", f"fps={a.fps},scale={W}:{H}:flags=area",
                          "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    n = len(raw) // (W * H * 3)
    v = np.frombuffer(raw[:n * W * H * 3], np.uint8).reshape(n, H, W, 3).astype(np.float32)
    regs = led_regions()
    leds = sorted(regs)
    out = np.zeros((n, len(leds), 3), np.float32)
    for k, led in enumerate(leds):
        y0, y1, x0, x1 = regs[led]
        out[:, k] = v[:, y0:y1, x0:x1].mean((1, 2))
    videotl.write_anv(a.out, out.round().astype(np.uint8).tobytes(), leds, a.fps)
    print(f"{n} fotogramas ({n / a.fps:.0f} s), {len(leds)} LEDs -> {a.out} ({os.path.getsize(a.out) / 1e3:.0f} KB)")


if __name__ == "__main__":
    main()
