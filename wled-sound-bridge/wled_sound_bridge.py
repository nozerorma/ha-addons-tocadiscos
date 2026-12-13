#!/usr/bin/env python3
"""Puente de audio WLED -> barra simetrica perimetral (DDP).

Lee los paquetes "audio sync v2" que emite el ESP32 con micro (UDP 11988,
multicast 239.0.0.1), los suaviza y dibuja una barra de volumen que crece desde
el centro inferior de la tele hacia arriba por los dos lados. Envia los pixeles
a WLED por DDP (UDP 4048). Solo stdlib, sin dependencias.

Modos:
  monitor  escucha y resume los paquetes (no envia nada)
  render   ademas calcula la barra y la envia a WLED (WLED vuelve solo a su
           preset ~2.5 s despues de dejar de recibir DDP)

Geometria (indices fisicos, la tira es continua, empieza abajo a la derecha):
  Right 0-13 sube | 14 apagado | Top 15-43 dcha->izda | 44 apagado
  Left 45-58 baja | 59 apagado | Bottom1 60-88 izda->dcha | 89 apagado
  Bottom2 90-119 dcha->izda (segunda fila, sobre Bottom1)
"""
import argparse
import json
import math
import os
import select
import signal
import socket
import struct
import sys
import threading
import time
import unicodedata
import urllib.request

from football import DEFAULT_APPS, FootballWatcher, football_active
from bedroom import FireGrid, Spectrum, ddp_chunks, music_grid, palette_from_frame
from animals import Timeline, build_timeline, fetch_presets
from autopilot import Autopilot
from modes import Bands, Fire, Smoother, render_music, to_frame
from nowplaying import HAClient
from videotl import AnimalsAnchor, VideoClock, VideoTimeline, download

SYNC_PORT, SYNC_GROUP, DDP_PORT = 11988, "239.0.0.1", 4048
N_LEDS = 120
# v2: header, pad, sampleRaw, sampleSmth, samplePeak, frameCounter, fft[16],
# zeroCrossings, magnitude, majorPeak  (44 bytes)
PKT = struct.Struct("<6s2sffBB16BHff")


def decode(data):
    """Devuelve dict con los campos utiles, o None si no es un paquete v2."""
    if len(data) != PKT.size:
        return None
    f = PKT.unpack(data)
    if f[0] != b"00002\x00":
        return None
    return {"raw": f[2], "smooth": f[3], "peak": bool(f[4]), "fft": f[6:22],
            "magnitude": f[23], "major_hz": f[24]}


def build_positions():
    """Posicion p de cada LED fisico: distancia al centro inferior a lo largo de
    un brazo (0 = centro de abajo, PMAX = centro de arriba). Ambos brazos son
    simetricos, asi un mismo p enciende izquierda y derecha a la vez."""
    pos = {}
    for k in range(29):                      # Bottom1 60-88
        pos[60 + k] = abs(k - 14)
    for k in range(30):                      # Bottom2 90-119 (misma columna)
        pos[90 + k] = abs(14.5 - k) - 0.5
    for j in range(14):
        pos[j] = 15 + j                      # Right 0-13, sube
        pos[45 + j] = 15 + (13 - j)          # Left 45-58, baja: p crece hacia arriba
    for k in range(29):                      # Top 15-43, centro k=14
        pos[15 + k] = 44 - abs(k - 14)
    return pos


POS = build_positions()
PMAX = max(POS.values())


class Level:
    """Volumen normalizado y suavizado (ataque/caida en segundos)."""

    def __init__(self, attack=0.25, decay=1.2, squelch=6.0, floor_peak=100.0, curve=0.5,
                 peak_decay=10.0, boost=1.3):
        self.attack, self.decay, self.curve = attack, decay, curve
        self.squelch, self.floor_peak = squelch, floor_peak
        self.peak_decay, self.boost = peak_decay, boost
        self.peak, self.value = floor_peak, 0.0

    def update(self, smooth, dt):
        # Referencia que sigue al maximo y cae en `peak_decay` s (auto-ganancia)
        self.peak = max(smooth, self.peak * math.exp(-dt / self.peak_decay), self.floor_peak)
        # Exponente <1 sube los sonidos bajos (dialogo); `boost` amplia el recorrido util
        target = 0.0 if smooth < self.squelch else min(1.0, min(1.0, smooth / self.peak) ** self.curve * self.boost)
        tau = self.attack if target > self.value else self.decay
        self.value += (target - self.value) * (1 - math.exp(-dt / tau))
        return self.value


COLORS = ((20, 70, 100), (60, 140, 190), (120, 190, 220))  # degradado suave


def color_at(t, palette=COLORS):
    """Interpola el degradado `palette` en t in [0,1]."""
    t = min(max(t, 0.0), 1.0) * (len(palette) - 1)
    i = min(int(t), len(palette) - 2)
    f = t - i
    return tuple(palette[i][c] + (palette[i + 1][c] - palette[i][c]) * f for c in range(3))


def render(level, softness=3.0, floor=0.06, palette=COLORS):
    """Frame RGB (bytes) de N_LEDS pixeles; los LEDs sin posicion quedan negros."""
    lit = level * (PMAX + 1)
    out = bytearray(N_LEDS * 3)
    for led, p in POS.items():
        a = min(max((lit - p) / softness, 0.0), 1.0)
        a = max(a, floor)                    # base tenue para que no se apague
        r, g, b = color_at(p / PMAX, palette)
        out[led * 3:led * 3 + 3] = bytes((int(r * a), int(g * a), int(b * a)))
    return bytes(out)


def ddp_packet(data, seq):
    """Cabecera DDP: flags 0x41 (v1 + push), seq, tipo 1, destino 1, offset 0."""
    return struct.pack("!BBBBLH", 0x41, seq & 0x0F or 1, 1, 1, 0, len(data)) + data


def open_sync_socket():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("", SYNC_PORT))
    s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                 socket.inet_aton(SYNC_GROUP) + socket.inet_aton("0.0.0.0"))
    return s


def wled_set(host, payload):
    """POST al estado JSON de WLED. True si respondio."""
    try:
        req = urllib.request.Request(f"http://{host}/json/state", data=json.dumps(payload).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=3).read()
        return True
    except Exception:
        return False


def wled_live_off(host):
    """Saca a WLED del modo en vivo (DDP) para que acepte de nuevo cambios de preset."""
    wled_set(host, {"live": False})


_CLEANUP = []                                  # acciones a ejecutar al salir (ver main)


def bedroom_clear(tx, host, n=851, off=None, sleep=time.sleep):
    """Deja la tira del dormitorio como estaba: WLED solo redibuja los LEDs de sus segmentos, asi que el ultimo
    fotograma DDP se queda fijo en los demas. Se envia negro a todos y luego se sale del modo en vivo."""
    black = bytes(n * 3)
    for k in range(3):
        for pkt in ddp_chunks(black, k + 1):
            tx.sendto(pkt, (host, DDP_PORT))
        sleep(0.04)
    (off or wled_live_off)(host)


class Gate:
    """Deja enviar solo si una entidad de HA tiene el estado pedido ('entidad=estado').
    Sin spec, siempre abierta. Si HA no responde, cerrada (no se pisa la tira)."""

    def __init__(self, spec, fetch=None, every=2.0):
        self.entity, _, self.state = spec.partition("=") if spec else ("", "", "")
        self.fetch, self.every = fetch or self._ha_state, every
        self._t, self._open = -1e9, False

    @staticmethod
    def _ha_state(entity):
        base = os.environ.get("HA_API_BASE", "http://supervisor/core/api")   # HA_* solo para pruebas locales
        token = os.environ.get("SUPERVISOR_TOKEN") or os.environ.get("HA_TOKEN", "")
        req = urllib.request.Request(f"{base}/states/{entity}", headers={"Authorization": "Bearer " + token})
        with urllib.request.urlopen(req, timeout=3) as r:
            return json.load(r)["state"]

    def open(self, now):
        if not self.entity:
            return True
        if now - self._t >= self.every:
            self._t = now
            try:
                self._open = self.fetch(self.entity) == self.state
            except Exception:
                self._open = False
        return self._open


class ModeSelect:
    """Modo elegido en HA (input_select): 'auto', 'hoguera' o 'musica'. Sin entidad o con error: auto."""

    def __init__(self, entity, fetch=None, every=2.0):
        self.entity, self.every = entity, every
        self.fetch = fetch or Gate._ha_state
        self._t, self._mode = -1e9, "auto"

    def force(self, mode, now):
        """Fija el modo local y retrasa la proxima lectura de HA para dar tiempo a que se actualice."""
        self._mode, self._t = mode, now

    def current(self, now):
        if not self.entity:
            return "auto"
        if now - self._t >= self.every:
            self._t = now
            try:
                s = unicodedata.normalize("NFKD", self.fetch(self.entity)).encode("ascii", "ignore").decode().lower()
                self._mode = ("hoguera" if s.startswith("hogu") else "musica" if s.startswith("mus")
                              else "animals" if s.startswith("anim") else "futbol" if s.startswith("fut")
                              else "encendida" if s.startswith("enc")
                              else "apagada" if s.startswith("apag") else "auto")
            except Exception:
                self._mode = "auto"
        return self._mode


def solar_bri(ha, entity="sensor.brillo_solar_dormitorio"):
    """Brillo de WLED para la barra de la tele segun el sensor solar: 12*s/40, entre 3 y 12."""
    try:
        return max(3, min(12, round(float(ha.state(entity)) * 12 / 40)))
    except Exception:
        return 8


def apply_effect(host, eff, tone, music_bri, ha):
    """Deja WLED como pide el efecto del piloto automatico. True si respondio."""
    if eff == "off":
        wled_live_off(host)
        return wled_set(host, {"on": False})
    if eff == "general":                    # encendida con el preset de la fase solar, sin DDP
        wled_live_off(host)
        payload = {"on": True}
        pid = tone.preset_id() if tone else None
        if pid:
            payload["ps"] = pid
        return wled_set(host, payload)
    return wled_set(host, {"on": True, "bri": solar_bri(ha) if eff == "tv" else music_bri})


def enforce_off(host):
    """Si WLED esta encendida y sin DDP cuando deberia estar apagada (algo la encendio por fuera), la apaga.
    True si tuvo que apagarla."""
    try:
        with urllib.request.urlopen(f"http://{host}/json/state", timeout=3) as r:
            if not json.load(r).get("on"):
                return False
        with urllib.request.urlopen(f"http://{host}/json/info", timeout=3) as r:
            if json.load(r).get("live"):
                return False                # recibe DDP de otro modo: no se toca
    except Exception:
        return False
    return wled_set(host, {"on": False})


class Applier:
    """Ejecuta `fn` en segundo plano: si WLED no responde (sin corriente) el bucle de fotogramas no se bloquea."""

    def __init__(self, fn):
        self.fn, self.busy, self.ok = fn, False, None

    def start(self, *args):
        if self.busy:
            return False
        self.busy, self.ok = True, None
        threading.Thread(target=self._run, args=args, daemon=True).start()
        return True

    def _run(self, *args):
        try:
            self.ok = bool(self.fn(*args))
        except Exception:
            self.ok = False
        finally:
            self.busy = False


def animals_finish(args, modes_sel, tx, now):
    """Termino el disco: pone el modo en Automatico en HA. True si se cambio."""
    print("animals: fin del disco, vuelvo a Automatico", flush=True)
    try:
        HAClient().call_service("input_select", "select_option",
                                {"entity_id": args.mode_entity, "option": "Autom\u00e1tico"})
        modes_sel.force("auto", now)        # evita reentrar si la lectura en cache aun dice animals
        if tx:
            wled_live_off(args.host)
        return True
    except Exception as e:                  # sin poder cambiar HA: se queda quieto, sin reiniciar
        print(f"animals: no pude cambiar el modo ({type(e).__name__})", flush=True)
        return False


def run(args):
    rx = open_sync_socket()
    tx = None if args.mode == "monitor" or args.dry_run else socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    lvl = Level(args.attack, args.decay, floor_peak=args.min_peak, curve=args.curve,
                peak_decay=args.peak_decay, boost=args.boost)
    gate, was_open = Gate(args.gate), None
    tone = None                             # tono del dia: color por defecto sin paleta de titulo/caratula
    if args.phase_entity:
        from tone import PhaseTone
        tone = PhaseTone(HAClient(), args.host, args.tone_cache, phase_entity=args.phase_entity,
                         log=lambda m: print(m, flush=True))
        tone.start()
    default_pal = tone.palette if tone else (lambda: list(COLORS))
    fb, fb_apps = None, tuple(a for a in args.football_apps.split(",") if a) or DEFAULT_APPS
    if args.football_calendars or args.football_boolean or args.mode_entity:   # paleta de futbol: modo Futbol o calendario
        fb = FootballWatcher(HAClient(), [c for c in args.football_calendars.split(",") if c], args.football_boolean,
                             host=args.host, cache_path=args.tone_cache, log=lambda m: print(m, flush=True))
        fb.start()
    np = None                               # titulo -> paleta (opcional)
    if args.now_playing:
        from nowplaying import NowPlaying
        np = NowPlaying(args.now_playing, args.np_package, args.np_interval, args.cache, foreground=args.np_foreground,
                        genre_weight=args.genre_weight, default=default_pal, log=lambda m: print(m, flush=True),
                        on_not_playing=None if args.dry_run else (lambda: wled_live_off(args.host)))
        np.start()
    modes_sel, mode, powered = ModeSelect(args.mode_entity), "auto", True
    pilot, ha_client, applier = Autopilot(args.off_grace), HAClient(), Applier(apply_effect)
    eff, applied, pending, next_apply, next_bri = None, None, None, 0.0, 0.0
    enforcer, next_enforce = Applier(enforce_off), 0.0
    fire, music = Fire(speed=args.fire_speed), None
    if args.mode_entity:
        from musicsrc import MusicSource
        music = MusicSource(default=default_pal, log=lambda m: print(m, flush=True))
        music.start()
    fast = Level(0.05, 0.25, floor_peak=args.min_peak, curve=args.curve, peak_decay=args.peak_decay, boost=args.boost)
    center, bands = Smoother(0.35, 1.5), Bands()
    timeline, t_mode, ha = None, 0.0, None
    vtl, vclock, seen_ev, anchor = None, VideoClock(), None, None     # ambilight del video (modo Animals)
    if args.mode_entity:
        anchor = AnimalsAnchor(HAClient(), vclock, log=lambda m: print(m, flush=True))
        anchor.start()
    bed_gate, bed_live = Gate(args.bedroom_gate), False
    bed_fire = FireGrid(args.bedroom_cols, args.bedroom_rows, args.bedroom_hidden, speed=args.fire_speed)
    bed_spec = Spectrum()                   # ecualizador del cuadro: 16 bandas del FFT a lo ancho
    if args.bedroom_host and tx:           # al parar (SIGTERM/Ctrl-C) tambien se deja limpia
        _CLEANUP.append(lambda: bed_live and bedroom_clear(tx, args.bedroom_host))
    sides, fft, t_anim, next_power = (Smoother(0.05, 0.22), Smoother(0.05, 0.22)), (0,) * 16, 0.0, 0.0
    t0 = last = time.monotonic()
    next_frame, next_print, seq, n, bad, last_pkt = t0, t0 + 1.0, 0, 0, 0, t0
    smooth, music_on = 0.0, False           # ultimo volumen suavizado recibido; si la fuente de musica esta activa
    while args.duration is None or time.monotonic() - t0 < args.duration:
        ready, _, _ = select.select([rx], [], [], max(0.0, next_frame - time.monotonic()))
        if ready:
            data, addr = rx.recvfrom(256)
            if args.source and addr[0] != args.source:
                continue
            pkt = decode(data)
            if pkt is None:
                bad += 1
                continue
            n += 1
            last_pkt = time.monotonic()
            smooth, fft = pkt["smooth"], pkt["fft"]
        now = time.monotonic()
        if now < next_frame:
            continue
        next_frame += 1.0 / args.fps
        dt, last = now - last, now
        silent = now - last_pkt > 2.0       # el ESP32 dejo de emitir
        value = lvl.update(0.0 if silent else smooth, dt)
        t_anim += dt
        vol = fast.update(0.0 if silent else smooth, dt)
        left, right = bands.update(fft, vol, dt)
        cen, sl, sr = center.update(value, dt), sides[0].update(left, dt), sides[1].update(right, dt)
        blevels = bed_spec.update(fft, dt) if args.bedroom_host else None
        b_pal = None                        # paleta con la que tambien pinta el dormitorio (si procede)
        new_mode = modes_sel.current(now)
        if new_mode != mode:                # cambio de modo desde HA
            print(f"modo: {mode} -> {new_mode}", flush=True)
            mode, powered, t_mode = new_mode, new_mode in ("auto", "encendida", "apagada"), now
            applied = None                  # al cambiar de modo se vuelve a poner la tira como toque
            vtl, timeline = None, None
            if mode == "animals":           # 1) ambilight del video si hay .anv; 2) si no, playlist ANIMALS de WLED
                try:
                    if args.animals_video and not os.path.exists(args.animals_video) and args.animals_video_url:
                        download(args.animals_video_url, args.animals_video)
                        print("animals: linea de tiempo del video descargada", flush=True)
                    if args.animals_video and os.path.exists(args.animals_video):
                        vtl = VideoTimeline(args.animals_video, args.video_sat, args.video_gain, args.video_gamma)
                        vclock.anchor(now, vtl.starts["potw1"])
                        seen_ev = None
                        print(f"animals: ambilight del video ({vtl.duration:.0f} s)", flush=True)
                except Exception as e:
                    vtl = None
                    print(f"animals: no pude cargar el video ({type(e).__name__}: {e})", flush=True)
            if mode == "animals" and vtl is None:
                try:
                    timeline = Timeline(build_timeline(fetch_presets(args.animals_host, args.animals_cache),
                                                       args.animals_playlist))
                    print(f"animals: playlist de {timeline.total:.0f} s", flush=True)
                except Exception as e:
                    timeline = None
                    print(f"animals: no pude cargar la playlist ({type(e).__name__}: {e})", flush=True)
            if anchor:
                (anchor.active.set if mode == "animals" else anchor.active.clear)()
            if mode == "auto" and tx:
                wled_live_off(args.host)
        is_open = gate.open(now) and mode == "auto"
        if is_open != was_open:             # avisa solo cuando cambia
            print(f"compuerta {'abierta: enviando DDP' if is_open else 'cerrada: WLED usa su preset'}", flush=True)
            was_open = is_open
            if np:                          # solo consulta la tele mientras se esta viendo algo
                np.set_active(is_open)
            if not is_open and tx and mode == "auto":
                wled_live_off(args.host)
        if music:                           # fuente de musica y vinilo: activa en Musica y en Automatico (para detectar que suena algo)
            want = mode in ("musica", "auto")
            if want != music_on:
                music_on = want
                music.set_active(want)
        eff = None                          # piloto automatico: apagada / general / tele / musica
        if mode in ("auto", "encendida", "apagada"):
            tv = np.state if (np and is_open) else "none"
            day = bool(args.night_only and tone and tone.phase in ("dawn", "day"))      # 'Led de tele solo de noche'
            eff = pilot.update(now, mode, tv, bool(music and music.playing), bool(music and music.vinyl), day)
            if applier.ok is not None and not applier.busy:              # resultado de la ultima orden a WLED
                if applier.ok:
                    applied = pending
                    print(f"tira: {pending}", flush=True)
                else:
                    next_apply = now + 10.0                              # WLED no responde: reintenta mas tarde
                applier.ok = None
            if tx and eff != applied and not applier.busy and now >= next_apply:
                pending = eff
                applier.start(args.host, eff, tone, args.music_bri, ha_client)
            elif tx and eff == "tv" == applied and now >= next_bri:      # el brillo solar cambia con las horas
                next_bri = now + 60.0
                wled_set(args.host, {"on": True, "bri": solar_bri(ha_client)})
            elif tx and eff == "off" == applied and not enforcer.busy and now >= next_enforce:
                next_enforce = now + 15.0                                # una automatizacion o la app pudo encenderla
                enforcer.start(args.host)
            if enforcer.ok is not None and not enforcer.busy:
                if enforcer.ok:
                    print("tira: estaba encendida con todo parado, la apago", flush=True)
                enforcer.ok = None
        if mode in ("hoguera", "musica", "animals", "futbol") and not powered and tx and now >= next_power:   # enciende la tira al entrar en el modo
            powered = wled_set(args.host, {"on": True, "bri": args.fire_bri if mode == "hoguera"
                                           else args.animals_bri if mode == "animals" else args.music_bri})
            next_power = now + 5.0          # si WLED no responde (sin corriente), reintenta
        frame = None
        if args.mode == "render":
            if mode == "hoguera":
                fire.step(dt)
                bed_fire.step(dt)
                frame = to_frame(fire.frame())
            elif mode == "animals" and vtl:
                ev = anchor.event if anchor else None
                if ev and ev is not seen_ev:        # nueva pista: reengancha el reloj del video
                    seen_ev = ev
                    pos = ev["position"] if ev["position"] is not None else (args.vinyl_lag if ev["source"] == "vinyl" else 0.0)
                    vclock.anchor(ev["at"], vtl.starts[ev["key"]] + pos)
                vt = vclock.time(now)
                if vtl.done(vt):
                    if animals_finish(args, modes_sel, tx, now):
                        mode = "auto"
                    vtl = None
                else:
                    vf = vtl.frame(vt)
                    frame = to_frame(vf)
                    b_pal = palette_from_frame(frame)
            elif mode in ("musica", "animals"):
                pal = None
                if mode == "musica":                        # el micro mueve las barras; HA solo da el color
                    pal = music.palette if music else default_pal()
                elif mode == "animals" and timeline:
                    if timeline.done(now - t_mode):         # termino el disco: de vuelta a Automatico
                        if animals_finish(args, modes_sel, tx, now):
                            mode = "auto"
                        timeline = None
                    else:
                        c1, c2, c3 = timeline.palette_at(now - t_mode)
                        pal = [c3, c1, c2]                  # render_music usa [1] como principal y [2] como acento
                if pal:
                    frame = to_frame(render_music(cen, sl, sr, pal, t_anim))
                    b_pal = pal
            elif mode == "futbol":                      # modo Futbol: la barra de la tele con los verdes, a mano
                frame = render(value, args.softness, args.floor, fb.palette() if fb else default_pal())
            elif eff == "musica":                       # suena musica o vinilo: barras y filas con la caratula
                frame = to_frame(render_music(cen, sl, sr, music.palette, t_anim))
            elif is_open and (np is None or np.state == "playing") and not silent:
                pal = music.palette if (np and np.is_music and music and music.playing) else (np.palette if np else default_pal())
                if fb and football_active(fb.live, bool(np and np.state == "playing"), np.app if np else "", fb_apps, fb.manual):
                    pal = fb.palette()                  # el futbol manda sobre la paleta del titulo
                frame = render(value, args.softness, args.floor, pal)
        if frame:
            seq += 1
            if tx:
                tx.sendto(ddp_packet(frame, seq), (args.host, DDP_PORT))
        if args.bedroom_host and tx and args.mode == "render":          # dormitorio: solo en los modos Hoguera/Musica/Animals
            bframe = None
            if bed_gate.open(now) and mode in ("hoguera", "musica", "animals"):
                if mode == "hoguera":
                    bframe = bed_fire.frame()
                elif b_pal:
                    bframe = music_grid(blevels, b_pal, t_anim, args.bedroom_cols, args.bedroom_rows, args.bedroom_hidden)
            if bframe:
                bed_live = True
                for pkt in ddp_chunks(bframe, seq):
                    tx.sendto(pkt, (args.bedroom_host, DDP_PORT))
            elif bed_live:                  # dejo de haber fotograma: WLED del dormitorio vuelve a lo suyo
                bed_live = False
                bedroom_clear(tx, args.bedroom_host)
        if now >= next_print:               # resumen cada segundo
            next_print += 1.0
            print(f"t={now - t0:5.1f}s paquetes={n} malos={bad} smooth={smooth:6.1f} "
                  f"nivel={value:4.2f}{' (sin paquetes)' if silent else ''}", flush=True)
    return n, bad


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=("monitor", "render"))
    ap.add_argument("--host", default="192.168.1.128", help="WLED destino (DDP)")
    ap.add_argument("--source", default="192.168.1.128", help="IP del ESP32 emisor ('' = cualquiera)")
    ap.add_argument("--fps", type=float, default=30.0)
    ap.add_argument("--attack", type=float, default=0.25, help="segundos de subida")
    ap.add_argument("--decay", type=float, default=1.2, help="segundos de bajada")
    ap.add_argument("--softness", type=float, default=3.0, help="LEDs de borde suave")
    ap.add_argument("--floor", type=float, default=0.06, help="brillo base 0-1")
    ap.add_argument("--min-peak", type=float, default=100.0, help="volumen que llena la barra como minimo")
    ap.add_argument("--curve", type=float, default=0.5, help="exponente de la curva (<1 sube lo bajo, >1 lo aplana)")
    ap.add_argument("--boost", type=float, default=1.3, help="multiplicador del nivel (recorrido de la barra)")
    ap.add_argument("--peak-decay", type=float, default=10.0, help="segundos que tarda en olvidar el maximo")
    ap.add_argument("--genre-weight", type=float, default=0.7, help="peso del genero frente al poster, 0-1")
    ap.add_argument("--gate", default="", help="'entidad=estado' de HA; solo envia si coincide")
    ap.add_argument("--now-playing", default="", help="media_player ADB de HA para leer titulo/estado ('' = apagado)")
    ap.add_argument("--np-package", default="", help="app cuya sesion multimedia se lee ('' = cualquiera, primero la app en primer plano)")
    ap.add_argument("--np-interval", type=float, default=15.0, help="segundos entre consultas")
    ap.add_argument("--cache", default="", help="fichero JSON de cache de paletas")
    ap.add_argument("--mode-entity", default="", help="input_select de HA con el modo (Automatico/Hoguera/Musica)")
    ap.add_argument("--animals-host", default="192.168.1.143", help="WLED con la playlist ANIMALS")
    ap.add_argument("--animals-playlist", default="100", help="id del preset playlist")
    ap.add_argument("--animals-cache", default="", help="cache de presets.json")
    ap.add_argument("--animals-video", default="", help="linea de tiempo .anv (ambilight del video)")
    ap.add_argument("--animals-video-url", default="", help="de donde descargarla la primera vez (red local)")
    ap.add_argument("--video-sat", type=float, default=1.5, help="saturacion del ambilight del video")
    ap.add_argument("--video-gain", type=float, default=1.8, help="ganancia del ambilight del video")
    ap.add_argument("--video-gamma", type=float, default=0.6, help="<1 levanta los oscuros del ambilight del video")
    ap.add_argument("--vinyl-lag", type=float, default=12.0, help="s que tarda Vinyl Listener en identificar la pista")
    ap.add_argument("--animals-bri", type=int, default=60, help="brillo de WLED al entrar en Animals")
    ap.add_argument("--bedroom-host", default="", help="WLED del dormitorio para seguir Hoguera/Musica/Animals por DDP ('' = no)")
    ap.add_argument("--bedroom-cols", type=int, default=85, help="LEDs por fila del cuadro del dormitorio (serpiente)")
    ap.add_argument("--bedroom-rows", type=int, default=10, help="filas del cuadro (la de arriba empieza a la derecha)")
    ap.add_argument("--bedroom-hidden", type=int, default=3, help="filas de abajo tapadas por la pintura: los efectos arrancan encima")
    ap.add_argument("--bedroom-gate", default="light.animals=on", help="'entidad=estado' de HA: solo sigue si coincide")
    ap.add_argument("--np-foreground", default="", help="media_player del Chromecast cuya app_id indica la app en primer plano")
    ap.add_argument("--football-calendars", default="", help="calendarios de HA con los partidos ('a,b'); '' = sin calendario")
    ap.add_argument("--football-boolean", default="", help="(en desuso: usa el modo Futbol de tele_modo) input_boolean 'estoy viendo futbol'")
    ap.add_argument("--football-apps", default=",".join(DEFAULT_APPS), help="apps que cuentan como futbol con el calendario")
    ap.add_argument("--phase-entity", default="sensor.fase_solar", help="fase solar de HA: elige el tono del dia ('' = cian fijo)")
    ap.add_argument("--tone-cache", default="", help="cache de presets.json de la tira de la tele")
    ap.add_argument("--night-only", type=int, default=1, help="1 = en Automatico la tira de la tele solo se enciende de noche (dawn y day = apagada)")
    ap.add_argument("--off-grace", type=float, default=120.0, help="s con todo parado antes de apagar la tira de la tele")
    ap.add_argument("--fire-speed", type=float, default=0.4, help="velocidad de la hoguera (1 = rapida, 0.4 = lenta)")
    ap.add_argument("--fire-bri", type=int, default=30, help="brillo de WLED al entrar en hoguera")
    ap.add_argument("--music-bri", type=int, default=30, help="brillo de WLED al entrar en musica")
    ap.add_argument("--duration", type=float, default=None, help="segundos (por defecto, sin fin)")
    ap.add_argument("--dry-run", action="store_true", help="calcula pero no envia DDP")
    args = ap.parse_args(argv)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))     # el add-on se para con SIGTERM: que corra la limpieza
    try:
        run(args)
    except KeyboardInterrupt:
        pass
    finally:
        for f in _CLEANUP:
            f()
    return 0


if __name__ == "__main__":
    sys.exit(main())
