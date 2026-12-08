"""Piloto automatico de la tira de la tele: decide que debe hacer segun lo que suene en cualquier sitio.

Efectos: 'off' (apagada), 'general' (encendida con el tono de la fase solar), 'tv' (barra de la tele) y
'musica' (barras y filas con la caratula). Prioridad: tele reproduciendo > vinilo > musica > pausa o margen > apagada.
`sel` es lo elegido en HA: 'auto', 'encendida' (override a encendida) o 'apagada' (override a apagada).
De dia (`day`) la tira de la tele solo se enciende con los overrides: es la regla de "Led de tele solo de noche".
Solo stdlib.
"""


class Autopilot:
    def __init__(self, grace=120.0):
        self.grace = grace                  # s con todo parado antes de apagar (evita parpadeos entre pistas)
        self.last_active, self.effective = None, "off"

    def update(self, now, sel, tv, music, vinyl, day=False):
        """tv: 'playing' | 'paused' | 'none'; music, vinyl, day: bool. Devuelve el efecto deseado."""
        active = tv in ("playing", "paused") or music or vinyl
        if sel == "apagada":
            eff = "off"
        elif sel == "encendida":
            eff = "general"
        elif day:
            eff = "off"                     # de dia, en Automatico, nunca encendida
        elif tv == "playing":
            eff = "tv"
        elif music or vinyl:
            eff = "musica"
        elif tv == "paused":
            eff = "general"                 # la pausa cuenta como reproduccion: se queda en modo general
        elif self.last_active is not None and now - self.last_active < self.grace:
            eff = "general"                 # margen tras parar, antes de apagar
        else:
            eff = "off"
        if sel == "auto" and active:
            self.last_active = now
        self.effective = eff
        return eff
