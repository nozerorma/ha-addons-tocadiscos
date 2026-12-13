"""Pruebas del puente: decodificador, geometria, suavizado, DDP. Sin red."""
import io
import json
import struct
import unittest

import animals as an
import bedroom as bd
import autopilot as ap_mod
import tone as tone_mod
import bedroom as bd
import datetime as dtm
import football as fbm
import videotl as vt
import modes as md
import musicsrc as ms
import nowplaying as np_mod
import tone as tn
import wled_sound_bridge as w


def make_packet(smooth=100.0, fft=tuple(range(16)), hdr=b"00002\x00"):
    return w.PKT.pack(hdr, b"\0\0", 90.0, smooth, 1, 7, *fft, 0, 1234.5, 523.25)


class Decode(unittest.TestCase):
    def test_roundtrip(self):
        p = w.decode(make_packet(smooth=77.5))
        self.assertAlmostEqual(p["smooth"], 77.5, places=3)
        self.assertEqual(p["fft"], tuple(range(16)))
        self.assertTrue(p["peak"])
        self.assertAlmostEqual(p["major_hz"], 523.25, places=2)

    def test_rejects_bad_header_and_length(self):
        self.assertIsNone(w.decode(make_packet(hdr=b"00001\x00")))
        self.assertIsNone(w.decode(make_packet()[:-1]))
        self.assertEqual(w.PKT.size, 44)


class Geometry(unittest.TestCase):
    def test_lit_leds_and_dark_corners(self):
        self.assertEqual(len(w.POS), 116)
        for corner in (14, 44, 59, 89):
            self.assertNotIn(corner, w.POS)

    def test_left_right_symmetry(self):
        # Mismo p en ambos lados: sube igual por derecha (0-13) e izquierda (58 a 45)
        self.assertEqual([w.POS[j] for j in range(14)],
                         [w.POS[58 - j] for j in range(14)])
        # Arriba: extremos (esquinas) con p menor que el centro
        self.assertEqual(w.POS[15 + 14], w.PMAX)
        self.assertEqual(w.POS[15], w.POS[43])
        # Abajo: centro es p=0 y las dos filas comparten columnas
        self.assertEqual(w.POS[74], 0)
        self.assertEqual(w.POS[60], w.POS[88])
        self.assertEqual(w.POS[90], w.POS[119])

    def test_p_continuous_along_arm(self):
        # En el borde derecho p debe crecer hacia arriba
        right = [w.POS[j] for j in range(14)]
        self.assertEqual(right, sorted(right))


class LevelAndRender(unittest.TestCase):
    def test_silence_is_zero_and_loud_rises_slowly(self):
        lv = w.Level()
        self.assertEqual(lv.update(0.0, 0.03), 0.0)
        v1 = lv.update(200.0, 0.03)
        self.assertTrue(0.0 < v1 < 0.2)          # sube gradualmente, no salta
        for _ in range(100):
            v = lv.update(200.0, 0.03)
        self.assertGreater(v, 0.9)
        for _ in range(5):
            v2 = lv.update(0.0, 0.03)
        self.assertGreater(v2, 0.7)              # cae despacio

    def test_render_full_and_empty(self):
        empty = w.render(0.0, floor=0.0)
        self.assertEqual(sum(empty), 0)
        full = w.render(1.0, floor=0.0)
        self.assertEqual(len(full), 360)
        for corner in (14, 44, 59, 89):          # esquinas siempre negras
            self.assertEqual(full[corner * 3:corner * 3 + 3], b"\0\0\0")
        self.assertGreater(full[74 * 3 + 2], 0)  # centro inferior encendido
        half = w.render(0.5, floor=0.0)
        self.assertEqual(half[(15 + 14) * 3:(15 + 14) * 3 + 3], b"\0\0\0")  # arriba aun apagado


class GateTest(unittest.TestCase):
    def test_no_spec_is_always_open(self):
        self.assertTrue(w.Gate("").open(0.0))

    def test_opens_only_on_matching_state_and_caches(self):
        calls = []
        g = w.Gate("select.x=Tele Gravcenter", fetch=lambda e: calls.append(e) or "Tele Gravcenter", every=2.0)
        self.assertTrue(g.open(0.0))
        self.assertTrue(g.open(1.0))
        self.assertEqual(len(calls), 1)             # dentro de 2 s no vuelve a consultar
        g2 = w.Gate("select.x=Tele Gravcenter", fetch=lambda e: "Night")
        self.assertFalse(g2.open(0.0))

    def test_ha_error_closes_gate(self):
        def boom(_):
            raise OSError("HA caido")
        self.assertFalse(w.Gate("select.x=a", fetch=boom).open(0.0))


class DDP(unittest.TestCase):
    def test_header(self):
        pkt = w.ddp_packet(b"\x01\x02\x03", 1)
        flags, seq, typ, dest, off, ln = struct.unpack("!BBBBLH", pkt[:10])
        self.assertEqual((flags, seq, dest, off, ln), (0x41, 1, 1, 0, 3))
        self.assertEqual(pkt[10:], b"\x01\x02\x03")
        self.assertEqual(w.ddp_packet(b"", 16)[1], 1)  # seq 0 no valido: se evita


SESSION = """package=com.stremio.one
      state=PlaybackState {state=PLAYING(3), position=3673916, buffered position=0, speed=1.0}
      metadata: size=3, description=The Lord of the Rings: The Rings of Power, S03E08 - The Doom of Men, null
      package=com.google.android.bluetooth
      state=PlaybackState {state=ERROR(7), position=0, speed=0.0, error=Audio por Bluetooth desconectado}
      metadata: null
      package=com.spotify.tv.android
      state=PlaybackState {state=NONE(0), position=-1}
      metadata: null"""


class NowPlayingTest(unittest.TestCase):
    def test_parse_session_real_output(self):
        s = np_mod.parse_session(SESSION)
        self.assertEqual((s["package"], s["state"]), ("com.stremio.one", "playing"))
        self.assertEqual(np_mod.clean_title(s["raw"]), ("The Lord of the Rings: The Rings of Power", True))

    def test_paused_and_nothing(self):
        self.assertEqual(np_mod.parse_session(SESSION.replace("PLAYING(3)", "PAUSED(2)"))["state"], "paused")
        self.assertIsNone(np_mod.parse_session("package=x\n      state=PlaybackState {state=NONE(0)}\n      metadata: null"))
        self.assertIsNone(np_mod.parse_session(""))

    def test_clean_title_movie_and_commas(self):
        self.assertEqual(np_mod.clean_title("Dune, null, null"), ("Dune", False))
        self.assertEqual(np_mod.clean_title("Lock, Stock and Two Smoking Barrels, null"),
                         ("Lock, Stock and Two Smoking Barrels", False))
        self.assertEqual(np_mod.clean_title("Show, S01E02"), ("Show", True))

    def test_lookup_prefers_exact_match_and_kind(self):
        def fake(url):
            if "/catalog/series/" in url:
                return json.dumps({"metas": [{"name": "Other", "imdb_id": "tt1"}, {"name": "The Show", "imdb_id": "tt2"}]}).encode()
            return json.dumps({"metas": [{"name": "The Show Movie", "imdb_id": "tt3"}]}).encode()
        kind, meta = np_mod.lookup("The Show", True, fake)
        self.assertEqual((kind, meta["imdb_id"]), ("series", "tt2"))
        self.assertEqual(np_mod.lookup("Nothing Here", False, lambda u: b'{"metas": []}'), None)

    def test_palette_from_image_picks_vivid_area_and_ordered(self):
        from PIL import Image
        im = Image.new("RGB", (100, 150), (200, 80, 10))              # naranja dominante
        im.paste((20, 20, 20), (0, 0, 100, 40))                        # banda casi negra
        im.paste((60, 120, 230), (0, 140, 100, 150))                   # banda azul pequena
        buf = io.BytesIO(); im.save(buf, "PNG")
        pal = np_mod.palette_from_image(buf.getvalue())
        self.assertEqual(len(pal), 3)
        lum = [sum(c) for c in pal]
        self.assertEqual(lum, sorted(lum))                             # oscuro -> claro
        self.assertTrue(all(sum(c) > 150 for c in pal))                # nada casi negro
        self.assertTrue(any(c[0] > c[2] + 60 for c in pal))            # el naranja esta

    def test_genre_palette_fallback(self):
        self.assertEqual(np_mod.genre_palette(["Drama", "Horror"])[1], (150, 20, 25))
        self.assertEqual(np_mod.genre_palette([]), list(np_mod.DEFAULT_COLORS))

    def test_poll_end_to_end_with_fakes_and_cache(self):
        from PIL import Image
        buf = io.BytesIO(); Image.new("RGB", (50, 75), (30, 160, 60)).save(buf, "PNG")

        def fake(url):
            if "catalog/series" in url:
                return json.dumps({"metas": [{"name": "The Lord of the Rings: The Rings of Power",
                                              "imdb_id": "tt7631058", "poster": "http://p/x"}]}).encode()
            if "/meta/" in url:
                return json.dumps({"meta": {"genres": ["Fantasy"]}}).encode()
            return buf.getvalue()

        class FakeHA:
            published = []
            def adb(self, entity): return SESSION
            def set_state(self, e, s, a): self.published.append((e, s, a))

        n = np_mod.NowPlaying("media_player.x", ha=FakeHA(), fetch=fake, log=lambda m: None)
        n.poll()
        self.assertEqual((n.state, n.title), ("playing", "The Lord of the Rings: The Rings of Power"))
        self.assertEqual(n.genres, ["Fantasy"])
        poster = np_mod.final_palette({'poster': [(0, 200, 0)] * 3, 'genres': []}, 0.7)
        self.assertEqual(poster, [(0, 200, 0)] * 3)                     # sin genero: solo poster
        self.assertEqual(n.palette, np_mod.ensure_visible(np_mod.blend(np_mod.match_genre(['Fantasy']), n.cache['thelordoftheringstheringsofpower']['poster'], 0.7)))
        self.assertEqual(FakeHA.published[-1][1], "playing")
        n.poll()                                                        # sin cambios: no republica
        self.assertEqual(len(FakeHA.published), 1)
        n.fetch = lambda u: (_ for _ in ()).throw(AssertionError("deberia usar cache"))
        n.title = ""; n.poll()                                          # titulo ya en cache: sin red

    def test_blend_and_genre_weight(self):
        g, p = [(100, 0, 0)] * 3, [(0, 100, 0)] * 3
        self.assertEqual(np_mod.blend(g, p, 1.0), g)
        self.assertEqual(np_mod.blend(g, p, 0.0), p)
        self.assertEqual(np_mod.blend(g, p, 0.7)[0], (70, 30, 0))
        horror = np_mod.match_genre(["Horror"])
        heavy = np_mod.final_palette({"genres": ["Horror"], "poster": [(0, 90, 120)] * 3}, 0.9)
        light = np_mod.final_palette({"genres": ["Horror"], "poster": [(0, 90, 120)] * 3}, 0.2)
        dist = lambda a, b: sum(abs(x - y) for ca, cb in zip(a, b) for x, y in zip(ca, cb))
        self.assertLess(dist(heavy, horror), dist(light, horror))        # mas peso -> mas cerca del genero
        self.assertEqual(np_mod.final_palette({"genres": [], "poster": None}, 0.7), list(np_mod.DEFAULT_COLORS))

    def test_dark_colours_are_lifted(self):
        pal = np_mod.final_palette({"genres": ["Horror"], "poster": None}, 0.7)   # el oscuro del genero es (70, 8, 10)
        self.assertTrue(all(max(c) >= 0.35 * 255 - 1 for c in pal))
        self.assertEqual(np_mod.ensure_visible([(200, 100, 50)]), [(200, 100, 50)])   # los claros no cambian

    def test_not_playing_callback_fires_once_on_change(self):
        calls, states = [], iter([SESSION, SESSION.replace("PLAYING(3)", "PAUSED(2)"),
                                  SESSION.replace("PLAYING(3)", "PAUSED(2)"), SESSION])

        class FakeHA:
            def adb(self, entity): return next(states)
            def set_state(self, e, s, a): pass

        n = np_mod.NowPlaying("e", ha=FakeHA(), fetch=lambda u: b'{"metas": []}', on_not_playing=lambda: calls.append(1),
                              log=lambda m: None)
        for expected in ("playing", "paused", "paused", "playing"):
            n.poll()
            self.assertEqual(n.state, expected)
        self.assertEqual(len(calls), 1)                                  # solo al pasar a pausa

    def test_level_reaches_further_with_new_defaults(self):
        old, new = w.Level(curve=1.5, boost=1.0, peak_decay=30.0), w.Level()
        for _ in range(300):
            a, b = old.update(40.0, 0.03), new.update(40.0, 0.03)       # dialogo medio-bajo
        self.assertGreater(b, a + 0.2)
        self.assertLessEqual(max(new.update(255.0, 0.03) for _ in range(100)), 1.0)

class FireTest(unittest.TestCase):
    def test_only_horizontal_strips_and_heat_decreases_upwards(self):
        f = md.Fire(seed=1)
        sums = [0.0, 0.0, 0.0]
        for i in range(400):
            f.step(1 / 30)
            if i > 100:
                fr = f.frame()
                for r, rows in enumerate((md.BOTTOM1, md.BOTTOM2, md.TOP)):
                    sums[r] += sum(sum(fr[led]) for led, _ in rows)
        self.assertGreater(sums[0], sums[1])
        self.assertGreater(sums[1], sums[2])                        # base > cuerpo > brasas
        side = {led for led, _ in md.RIGHT} | {led for led, _ in md.LEFT}
        self.assertTrue(side.isdisjoint(f.frame()))                 # laterales apagados
        self.assertEqual(len(f.frame()), 29 + 30 + 29)

    def test_heat_color_ramp(self):
        self.assertEqual(md.heat_color(0.0), (0, 0, 0))
        r, g, b = md.heat_color(1.0)
        self.assertTrue(r > 200 and g > 180)                        # llama casi amarilla


class SlowFireAndSideBarsTest(unittest.TestCase):
    @staticmethod
    def activity(**kw):
        f = md.Fire(seed=5, **kw)
        prev, tot, n = None, 0.0, 0
        for i in range(30 * 40):
            f.step(1 / 30)
            if i < 150:
                continue
            v = {led: sum(c) for led, c in f.frame().items()}
            if prev:
                tot += sum(abs(v[k] - prev[k]) for k in v) / len(v)
                n += 1
            prev = v
        return tot / n

    def test_default_fire_is_much_slower_than_the_old_one(self):
        old = self.activity(speed=1.0, smooth=0.0)
        self.assertLess(self.activity(), old * 0.2)                 # al menos 5 veces mas lenta

    def test_slow_fire_keeps_the_row_brightness_order(self):
        f = md.Fire(seed=2)
        sums = [0.0] * 3
        for i in range(30 * 40):
            f.step(1 / 30)
            if i > 150:
                fr = f.frame()
                for r, rows in enumerate((md.BOTTOM1, md.BOTTOM2, md.TOP)):
                    sums[r] += sum(sum(fr[led]) for led, _ in rows)
        self.assertGreater(sums[0], sums[1])
        self.assertGreater(sums[1], sums[2])

    def test_side_bars_only_light_from_the_bottom_up(self):
        pal = [(0, 0, 0), (200, 40, 30), (250, 160, 120)]
        px = md.render_music(0.0, 0.0, 0.0, pal, 0.0)
        for side in (md.LEFT, md.RIGHT):
            for led, h in side:                                     # en silencio solo el LED de abajo lleva brillo base
                self.assertEqual(sum(px[led]) > 0, h == 0)
        px = md.render_music(0.0, 0.5, 0.5, pal, 0.0)
        for side in (md.LEFT, md.RIGHT):
            lit = sorted(h for led, h in side if sum(px[led]) > 0)
            self.assertEqual(lit, list(range(len(lit))))            # tramo continuo que parte de abajo
            self.assertNotIn(13, lit)                               # el extremo de arriba sigue apagado


class MusicModeTest(unittest.TestCase):
    PAL = [(40, 10, 10), (200, 40, 30), (250, 160, 120)]

    def lit(self, px, leds): return sum(1 for led in leds if sum(px[led]) > 60)

    def test_centre_fills_bottom_to_top_and_sides_are_bars(self):
        rows = [[led for led, _ in r] for r in (md.BOTTOM1, md.BOTTOM2, md.TOP)]
        low = md.render_music(0.2, 0.0, 0.0, self.PAL, 0.0)
        mid = md.render_music(0.5, 0.0, 0.0, self.PAL, 0.0)
        high = md.render_music(1.0, 1.0, 0.5, self.PAL, 0.0)
        self.assertGreater(self.lit(low, rows[0]), 20)              # primero la fila de abajo
        self.assertEqual(self.lit(low, rows[2]), 0)
        self.assertGreater(self.lit(mid, rows[1]), 5)               # luego la segunda
        self.assertEqual(self.lit(mid, rows[2]), 0)
        self.assertGreater(self.lit(high, rows[2]), 20)             # y por ultimo la de arriba
        left, right = [led for led, _ in md.LEFT], [led for led, _ in md.RIGHT]
        self.assertEqual((self.lit(high, left), self.lit(high, right)), (14, 7))   # barras independientes
        heights = [h for led, h in md.RIGHT if sum(high[led]) > 60]
        self.assertEqual(max(heights), 6)                           # nivel 0.5 -> mitad de la barra

    def test_left_bar_grows_upwards(self):
        px = md.render_music(0.0, 0.5, 0.0, self.PAL, 0.0)
        lit_heights = sorted(h for led, h in md.LEFT if sum(px[led]) > 60)
        self.assertEqual(lit_heights, list(range(7)))               # desde abajo (h=0) hacia arriba

    def test_bands_use_fft_and_fall_back_when_pegged(self):
        b = md.Bands()
        fft = [200] * 4 + [0] * 5 + [40] * 6 + [0]                  # graves fuertes, agudos flojos
        for _ in range(50):
            l, r = b.update(fft, 0.5, 0.03)
        self.assertGreater(l, 0.9)
        self.assertLess(r, 1.01)
        pegged = [254] * 16                                         # todo saturado: usa el volumen
        b2 = md.Bands()
        for _ in range(300):
            l2, r2 = b2.update(pegged, 0.3, 0.03)
        self.assertEqual((l2, r2), (0.3, 0.3))

    def test_smoother_rates(self):
        s = md.Smoother(0.05, 0.5)
        up = s.update(1.0, 0.1)
        self.assertGreater(up, 0.8)                                 # ataque rapido
        down = s.update(0.0, 0.1)
        self.assertGreater(down, up * 0.7)                          # caida mas lenta


class ModeSelectTest(unittest.TestCase):
    def test_force_delays_next_read(self):
        s = w.ModeSelect("input_select.x", fetch=lambda e: "Animals", every=2.0)
        self.assertEqual(s.current(0.0), "animals")
        s.force("auto", 10.0)
        self.assertEqual(s.current(11.0), "auto")                   # aun dentro de los 2 s: no relee
        self.assertEqual(s.current(12.5), "animals")                # luego vuelve a leer a HA

    def test_mapping_with_accents_and_errors(self):
        for state, mode in (("Hoguera", "hoguera"), ("Música", "musica"), ("Musica", "musica"),
                            ("Automático", "auto"), ("Animals", "animals"), ("raro", "auto")):
            self.assertEqual(w.ModeSelect("input_select.x", fetch=lambda e, s=state: s).current(0.0), mode)
        def boom(_): raise OSError
        self.assertEqual(w.ModeSelect("input_select.x", fetch=boom).current(0.0), "auto")
        self.assertEqual(w.ModeSelect("").current(0.0), "auto")


class MusicSourceTest(unittest.TestCase):
    STATES = [
        {"entity_id": "media_player.chromecast_salon_2", "state": "playing", "attributes": {"media_title": "x"}},
        {"entity_id": "media_player.samsung_tv", "state": "playing", "attributes": {"device_class": "tv"}},
        {"entity_id": "media_player.echo_a", "state": "playing", "attributes": {"media_title": "Sin portada"}},
        {"entity_id": "media_player.echo_pair", "state": "playing",
         "attributes": {"media_title": "Nocturne", "media_artist": "Chopin", "entity_picture": "/api/media_player_proxy/x"}},
        {"entity_id": "media_player.otro", "state": "idle", "attributes": {"media_title": "no"}},
    ]

    def test_pick_player_skips_tv_and_prefers_cover(self):
        p = ms.pick_player(self.STATES)
        self.assertEqual((p["entity"], p["title"], p["artist"]), ("media_player.echo_pair", "Nocturne", "Chopin"))
        self.assertIsNone(ms.pick_player([self.STATES[0], self.STATES[1], self.STATES[4]]))

    def test_poll_builds_palette_from_cover_and_caches(self):
        from PIL import Image
        buf = io.BytesIO(); Image.new("RGB", (60, 60), (30, 90, 200)).save(buf, "PNG")
        calls = []

        class FakeHA:
            def states(self): return MusicSourceTest.STATES
            def picture(self, path): calls.append(path); return buf.getvalue()

        src = ms.MusicSource(ha=FakeHA(), log=lambda m: None)
        src.poll()
        self.assertTrue(src.playing and src.title == "Nocturne")
        self.assertTrue(all(c[2] > c[0] for c in src.palette))      # caratula azul -> paleta azulada
        src.poll()
        self.assertEqual(len(calls), 1)                             # misma cancion: sin descargar otra vez


PRESETS = {
    "100": {"playlist": {"ps": [200, 211], "dur": [850, 1030], "transition": [70, 70]}},
    "200": {"seg": [{"col": [[255, 180, 120], [120, 90, 70], [80, 120, 160]]}]},
    "211": {"seg": [{"col": [[210, 160, 140], [120, 90, 70], [90, 120, 160]]}]},
}


class AnimalsTest(unittest.TestCase):
    def test_timeline_durations_and_fade(self):
        tl = an.Timeline(an.build_timeline(PRESETS))
        self.assertEqual(round(tl.total), 188)                      # 85 s + 103 s
        self.assertEqual(tl.palette_at(10)[0], (255, 180, 120))
        mid = tl.palette_at(85 + 3.5)[0]                            # a mitad del fundido de 7 s
        self.assertTrue(210 < mid[0] < 255)
        self.assertEqual(tl.palette_at(85 + 20)[0], (210, 160, 140))
        self.assertFalse(tl.done(187)); self.assertTrue(tl.done(188))

    def test_fetch_presets_falls_back_to_cache(self):
        import os, tempfile
        d = tempfile.mkdtemp()
        cache = os.path.join(d, "p.json")
        json.dump(PRESETS, open(cache, "w"))
        self.assertEqual(an.fetch_presets("203.0.113.1", cache, timeout=0.2), PRESETS)   # host inalcanzable
        with self.assertRaises(Exception):
            an.fetch_presets("203.0.113.1", None, timeout=0.2)


class VideoTimelineTest(unittest.TestCase):
    def make(self, frames_rgb, fps=2, **kw):
        import os, tempfile
        path = os.path.join(tempfile.mkdtemp(), "t.anv")
        leds = [10, 11]
        data = b"".join(bytes(sum(([r, g, b], [r, g, b]), [])) for r, g, b in frames_rgb)
        vt.write_anv(path, data, leds, fps)
        return vt.VideoTimeline(path, **kw)

    def test_roundtrip_and_interpolation(self):
        tl = self.make([(0, 0, 0), (100, 50, 0), (200, 100, 0)], sat=1.0, gain=1.0)
        self.assertEqual((tl.n, tl.duration, sorted(tl.leds)), (3, 1.5, [10, 11]))
        self.assertEqual(tl.frame(0.0)[10], (0.0, 0.0, 0.0))
        r, g, b = tl.frame(0.25)[10]                                # a mitad entre fotograma 0 y 1
        self.assertAlmostEqual(r, 50.0); self.assertAlmostEqual(g, 25.0)
        self.assertTrue(tl.done(1.5) and not tl.done(1.4))

    def test_saturation_and_gain(self):
        flat = self.make([(120, 120, 120)], sat=2.0, gain=1.0).frame(0)[10]
        self.assertTrue(all(abs(c - 120) < 1 for c in flat))        # un gris no cambia con la saturacion
        tint = self.make([(150, 100, 50)], sat=1.0, gain=1.0).frame(0)[10]
        more = self.make([(150, 100, 50)], sat=2.0, gain=1.0).frame(0)[10]
        self.assertGreater(more[0] - more[2], tint[0] - tint[2])    # mas saturado
        self.assertEqual(self.make([(200, 200, 200)], sat=1.0, gain=3.0).frame(0)[10], (255.0, 255.0, 255.0))

    def test_gamma_lifts_darks(self):
        base = self.make([(40, 40, 40)], sat=1.0, gain=1.0, gamma=1.0).frame(0)[10][0]
        lift = self.make([(40, 40, 40)], sat=1.0, gain=1.0, gamma=0.6).frame(0)[10][0]
        self.assertAlmostEqual(base, 40.0)
        self.assertAlmostEqual(lift, 83.9, delta=0.5)                   # (40/255)^0.6 * 255
        self.assertEqual(self.make([(255, 255, 255)], sat=1.0, gain=1.0, gamma=0.6).frame(0)[10][0], 255.0)

    def test_bad_file(self):
        import os, tempfile
        p = os.path.join(tempfile.mkdtemp(), "x.anv"); open(p, "wb").write(b"nope")
        with self.assertRaises(ValueError):
            vt.VideoTimeline(p)

    def test_clock(self):
        c = vt.VideoClock(); c.anchor(10.0, 92.0)
        self.assertEqual(c.time(15.0), 97.0)
        c.anchor(20.0, 1116.0)
        self.assertEqual(c.time(20.5), 1116.5)


class TrackTest(unittest.TestCase):
    def test_track_key(self):
        for title, clock, key in (("Pigs on the Wing, Part 1", 0, "potw1"), ("Pigs on the Wing (Part Two)", 0, "potw2"),
                                  ("Pigs on the Wing", 10, "potw1"), ("Pigs on the Wing", 2400, "potw2"),
                                  ("Dogs", 0, "dogs"), ("Pigs (Three Different Ones)", 0, "pigs"),
                                  ("Sheep", 0, "sheep"), ("Wish You Were Here", 0, None), (None, 0, None)):
            self.assertEqual(vt.track_key(title, clock), key, title)

    def test_find_track_player_with_position(self):
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat()
        states = [{"entity_id": "media_player.echo_pair", "state": "playing",
                   "attributes": {"media_title": "Dogs", "media_artist": "Pink Floyd", "media_position": 30,
                                  "media_position_updated_at": now}},
                  {"entity_id": "media_player.chromecast_x", "state": "playing", "attributes": {"media_title": "Sheep"}}]
        f = vt.find_track(states)
        self.assertEqual((f["key"], f["source"]), ("dogs", "player"))
        self.assertTrue(30 <= f["position"] < 32)
        states[0]["attributes"]["media_artist"] = "Someone Else"
        self.assertIsNone(vt.find_track(states))                     # otro artista: se ignora (y el Chromecast no cuenta)

    def test_find_track_vinyl_sensor(self):
        states = [{"entity_id": "sensor.vinyl_listener_vinyl_title", "state": "Sheep", "attributes": {}},
                  {"entity_id": "sensor.vinyl_listener_vinyl_artist", "state": "Pink Floyd", "attributes": {}}]
        f = vt.find_track(states)
        self.assertEqual((f["key"], f["source"], f["position"]), ("sheep", "vinyl", None))
        states[0]["state"] = "unknown"
        self.assertIsNone(vt.find_track(states))

    def test_anchor_thread_poll_emits_once_per_track(self):
        class FakeHA:
            seq = iter(["Dogs", "Dogs", "Pigs (Three Different Ones)"])
            def states(self):
                return [{"entity_id": "media_player.x", "state": "playing", "attributes": {"media_title": next(self.seq)}}]
        a = vt.AnimalsAnchor(FakeHA(), vt.VideoClock(), log=lambda m: None)
        a.poll(1.0); first = a.event
        a.poll(2.0)
        self.assertIs(a.event, first)                                # misma pista: sin evento nuevo
        a.poll(3.0)
        self.assertEqual(a.event["key"], "pigs")

TELE_PRESETS = {
    "8": {"n": "Dusk", "seg": [{"col": [[255, 234, 159], [181, 73, 122], [242, 129, 123]]}]},
    "9": {"n": "Night", "seg": [{"col": [[164, 228, 246], [22, 25, 46], [14, 16, 29]]}]},
    "10": {"n": "Otro", "seg": [{"col": [[1, 2, 3], [4, 5, 6], [7, 8, 9]]}]},
}


class ToneTest(unittest.TestCase):
    class FakeHA:
        def __init__(self, phase): self.phase, self.published = phase, []
        def state(self, e): return self.phase
        def set_state(self, e, s, a): self.published.append((e, s, a))

    def make(self, phase, presets=TELE_PRESETS):
        ha = self.FakeHA(phase)
        return ha, tn.PhaseTone(ha, "h", fetch=lambda host, cache: presets, log=lambda m: None)

    def test_preset_colors_and_palette_order(self):
        self.assertEqual(tn.preset_colors(TELE_PRESETS, "Dusk")[0], (255, 234, 159))
        self.assertIsNone(tn.preset_colors(TELE_PRESETS, "Day"))
        pal = tn.tone_palette(tn.preset_colors(TELE_PRESETS, "Dusk"))
        lum = [sum(c) for c in pal]
        self.assertEqual(lum, sorted(lum))                          # oscuro -> claro
        self.assertEqual(pal[-1], (255, 234, 159))                  # la crema es lo mas claro
        night = tn.tone_palette(tn.preset_colors(TELE_PRESETS, "Night"))
        self.assertTrue(all(max(c) >= 0.35 * 255 - 1 for c in night))   # el azul casi negro se levanta
        self.assertNotEqual(night[0], night[1])                          # y el color medio no se pierde
        self.assertGreater(sum(night[1]), sum(night[0]) + 100)

    def test_refresh_uses_phase_preset_and_publishes_once(self):
        ha, t = self.make("dusk")
        t.refresh(0.0)
        self.assertEqual(t.phase, "dusk")
        self.assertEqual(t.palette()[-1], (255, 234, 159))
        self.assertEqual(ha.published[-1][2]["colores"][0], [255, 234, 159])   # colores en el orden del preset
        t.refresh(1.0)
        self.assertEqual(len(ha.published), 1)                       # sin cambios no republica
        ha.phase = "night"
        t.refresh(2.0)
        self.assertEqual(t.palette()[-1], (164, 228, 246))

    def test_missing_preset_falls_back_to_night_and_errors_keep_last(self):
        ha, t = self.make("day")                                     # no existe el preset Day
        t.refresh(0.0)
        self.assertEqual(t.palette()[-1], (164, 228, 246))
        before = t.palette()
        ha.state = lambda e: (_ for _ in ()).throw(OSError("HA caido"))
        t.refresh(1.0)
        self.assertEqual(t.palette(), before)

    def test_no_data_uses_the_day_tone_not_fixed_cyan(self):
        tone_pal = [(10, 20, 30), (40, 50, 60), (70, 80, 90)]
        n = np_mod.NowPlaying("e", ha=None, fetch=lambda u: b'{"metas": []}', default=lambda: tone_pal, log=lambda m: None)
        self.assertEqual(n.palette, tone_pal)                        # sin titulo
        n.resolve("Algo sin datos", False)
        n._palette = None                                            # el titulo no trajo genero ni poster
        self.assertEqual(n.palette, tone_pal)
        n._palette = [(1, 1, 1)] * 3                                 # con paleta del titulo, esa manda
        self.assertEqual(n.palette, [(1, 1, 1)] * 3)
        src = ms.MusicSource(ha=None, default=lambda: tone_pal, log=lambda m: None)
        self.assertEqual(src.palette, tone_pal)                      # cancion sin caratula

MULTI = """package=com.google.android.bluetooth
      state=PlaybackState {state=PLAYING(3), position=0}
      metadata: size=3, description=Audio, null, null
      package=com.stremio.one
      state=PlaybackState {state=PAUSED(2), position=100}
      metadata: size=3, description=Dune, null, null
      package=com.movistar.plus
      state=PlaybackState {state=PLAYING(3), position=5}
      metadata: size=3, description=La Casa de Papel, T2 E4 - El plan, null
      package=com.spotify.tv.android
      state=PlaybackState {state=PLAYING(3), position=9}
      metadata: size=3, description=Pigs on the Wing (Part 1), Pink Floyd, null"""


class AnyAppTest(unittest.TestCase):
    def test_auto_selection_prefers_foreground_then_playing_and_skips_system(self):
        s = np_mod.parse_session(MULTI, "", None)
        self.assertEqual(s["package"], "com.movistar.plus")          # reproduciendo y no bloqueada (el Bluetooth no cuenta)
        s = np_mod.parse_session(MULTI, "", "com.stremio.one")
        self.assertEqual(s["package"], "com.stremio.one")            # la app en primer plano gana, aunque este en pausa
        s = np_mod.parse_session(MULTI, "", "com.spotify.tv.android")
        self.assertEqual(s["package"], "com.spotify.tv.android")
        self.assertEqual(np_mod.parse_session(MULTI, "com.stremio.one")["package"], "com.stremio.one")   # paquete concreto, como antes
        self.assertIsNone(np_mod.parse_session("package=com.google.android.bluetooth\n      state=PlaybackState {state=PLAYING(3)}\n"
                                               "      metadata: size=1, description=x, null", "", None))

    def test_clean_title_other_apps(self):
        self.assertEqual(np_mod.clean_title("La Casa de Papel, T2 E4 - El plan, null"), ("La Casa de Papel", True))
        self.assertEqual(np_mod.clean_title("Dark, Temporada 3 - Episodio 2, null"), ("Dark", True))
        self.assertEqual(np_mod.clean_title("Dune, null, null"), ("Dune", False))
        self.assertEqual(np_mod.clean_title("Lock, Stock and Two Smoking Barrels, null"), ("Lock, Stock and Two Smoking Barrels", False))

    def test_music_app_skips_cinemeta_and_flags_music(self):
        class FakeHA:
            seen = []
            def adb(self, entity): return MULTI
            def attr(self, entity, name): return "com.spotify.tv.android"
            def set_state(self, e, s, a): FakeHA.seen.append((s, a))

        def no_net(url): raise AssertionError("las canciones no se buscan en Cinemeta")
        n = np_mod.NowPlaying("e", ha=FakeHA(), fetch=no_net, foreground="media_player.x", log=lambda m: None)
        n.poll()
        self.assertTrue(n.is_music)
        self.assertEqual((n.state, n.title, n.app), ("playing", "Pigs on the Wing (Part 1), Pink Floyd", "com.spotify.tv.android"))
        self.assertEqual(FakeHA.seen[-1][1]["app"], "com.spotify.tv.android")

    def test_video_app_still_uses_cinemeta(self):
        calls = []

        class FakeHA:
            def adb(self, entity): return MULTI
            def attr(self, entity, name): return "com.movistar.plus"
            def set_state(self, e, s, a): pass

        def fake(url):
            calls.append(url)
            return json.dumps({"metas": []}).encode()
        n = np_mod.NowPlaying("e", ha=FakeHA(), fetch=fake, foreground="media_player.x", log=lambda m: None)
        n.poll()
        self.assertFalse(n.is_music)
        self.assertTrue(any("catalog/series" in c for c in calls))     # episodio -> serie primero

    def test_pick_player_prefers_most_recent(self):
        states = [{"entity_id": "media_player.a", "state": "playing", "last_changed": "2026-12-06T10:00:00",
                   "attributes": {"media_title": "A", "entity_picture": "/x"}},
                  {"entity_id": "media_player.b", "state": "playing", "last_changed": "2026-12-06T12:00:00",
                   "attributes": {"media_title": "B", "entity_picture": "/y"}}]
        self.assertEqual(ms.pick_player(states)["entity"], "media_player.b")


class BedroomClearTest(unittest.TestCase):
    def test_clear_sends_black_to_every_led_then_leaves_live_mode(self):
        sent, offs = [], []

        class Tx:
            def sendto(self, pkt, addr): sent.append((pkt, addr))

        w.bedroom_clear(Tx(), "192.168.1.143", off=offs.append, sleep=lambda s: None)
        self.assertEqual(len(sent), 3 * 2)                              # 3 fotogramas negros de 2 paquetes (851 LEDs)
        self.assertTrue(all(not any(pkt[10:]) for pkt, _ in sent))      # solo ceros
        self.assertEqual(sum(len(pkt) - 10 for pkt, _ in sent[:2]), 851 * 3)
        self.assertEqual({a for _, a in sent}, {("192.168.1.143", 4048)})
        self.assertEqual(offs, ["192.168.1.143"])                        # y despues sale del modo en vivo

    def test_cleanup_runs_even_on_sigterm_exit(self):
        calls = []
        w._CLEANUP.append(lambda: calls.append(1))
        try:
            import sys as _sys
            def fake_run(args): raise SystemExit(0)
            orig = w.run
            w.run = fake_run
            try:
                with self.assertRaises(SystemExit):
                    w.main(["monitor"])
            finally:
                w.run = orig
        finally:
            w._CLEANUP.clear()
        self.assertEqual(calls, [1])


class BedroomTest(unittest.TestCase):
    def test_ddp_chunks_split_with_offsets_and_single_push(self):
        data = bytes(bd.N_LEDS * 3)
        ch = bd.ddp_chunks(data, 3)
        self.assertEqual([len(c) - 10 for c in ch], [1440, 1113])
        self.assertEqual([c[0] for c in ch], [0x40, 0x41])            # push solo en el ultimo
        self.assertEqual([int.from_bytes(c[4:8], "big") for c in ch], [0, 1440])
        self.assertEqual(len(bd.ddp_chunks(bytes(360), 1)), 1)        # la tele cabe en un paquete

    def test_music_line_fills_from_led0(self):
        pal = [(0, 0, 0), (200, 40, 30), (250, 160, 120)]
        f = bd.music_line(0.5, 0.0, pal, 0.0)
        self.assertEqual(len(f), bd.N_LEDS * 3)
        half = len(f) // 2
        self.assertGreater(sum(f[:half]), 20 * sum(f[half:]))          # lleno por delante, apagado por detras
        self.assertLess(sum(bd.music_line(0.1, 0.0, pal, 0.0)), sum(bd.music_line(0.9, 0.0, pal, 0.0)))

    def test_embers_are_warm_dim_and_slow(self):
        e = bd.EmberLine(seed=1)
        for _ in range(120):
            e.step(1 / 30)
        f = e.frame()
        self.assertEqual(len(f), bd.N_LEDS * 3)
        reds = sum(f[0::3]); greens = sum(f[1::3]); blues = sum(f[2::3])
        self.assertTrue(reds > greens > blues)                         # tono de brasa
        before = e.frame()
        e.step(1 / 30)
        diff = sum(abs(a - b) for a, b in zip(before, e.frame())) / len(before)
        self.assertLess(diff, 3.0)                                     # de un fotograma al siguiente casi no cambia

    def test_palette_from_frame(self):
        pal = bd.palette_from_frame(bytes([200, 100, 50] * 20))
        self.assertEqual(pal[1], (200, 100, 50))
        self.assertTrue(sum(pal[0]) < sum(pal[1]) < sum(pal[2]))
        self.assertEqual(len(bd.palette_from_frame(bytes(30))), 3)     # fotograma negro: paleta de reserva

MOVISTAR = """package=com.google.android.bluetooth
      state=PlaybackState {state=ERROR(7), position=0, error=Audio por Bluetooth desconectado}
      metadata: null
      package=com.spotify.tv.android
      state=PlaybackState {state=NONE(0), position=14802}
      metadata: size=24, description=EL TIEMPO QUE TU ME DAS, Hard GZ, Dualy, null
===FG===
FG=com.movistarplus.androidtv
package:com.movistarplus.androidtv uid:10140
u/pid:1000/663 state:idle
u/pid:10046/31069 state:idle
u/pid:10140/20719 state:stopped
u/pid:10140/20719 state:stopped
u/pid:10140/20719 state:started"""


class NoSessionAppTest(unittest.TestCase):
    def test_parse_audio_real_output(self):
        self.assertEqual(np_mod.parse_audio(MOVISTAR), ("com.movistarplus.androidtv", "playing"))
        self.assertEqual(np_mod.parse_audio(MOVISTAR.replace("state:started", "state:paused"))[1], "paused")
        self.assertEqual(np_mod.parse_audio(MOVISTAR.replace("state:started", "state:stopped"))[1], None)
        self.assertEqual(np_mod.parse_audio("sin nada"), (None, None))
        no_uid = MOVISTAR.replace("package:com.movistarplus.androidtv uid:10140\n", "")
        self.assertEqual(np_mod.parse_audio(no_uid)[1], None)           # sin uid no se puede asegurar nada

    def test_playing_without_session_uses_day_tone_and_ignores_unrelated_sessions(self):
        tone_pal = [(1, 2, 3), (4, 5, 6), (7, 8, 9)]
        pub = []

        class FakeHA:
            def adb(self, entity): return MOVISTAR
            def set_state(self, e, s, a): pub.append((s, a))

        n = np_mod.NowPlaying("e", ha=FakeHA(), fetch=lambda u: (_ for _ in ()).throw(AssertionError("sin titulo no hay busqueda")),
                              default=lambda: tone_pal, log=lambda m: None)
        n.poll()
        # la sesion de Spotify esta en NONE (no cuenta) y Movistar no tiene sesion pero si audio -> reproduciendo
        self.assertEqual((n.state, n.title, n.app, n.is_music), ("playing", "", "com.movistarplus.androidtv", False))
        self.assertEqual(n.palette, tone_pal)
        self.assertEqual(pub[-1][0], "playing")
        n.ha = type("H", (), {"adb": lambda s, e: MOVISTAR.replace("state:started", "state:paused"), "set_state": lambda s, e, st, a: pub.append((st, a))})()
        n.poll()
        self.assertEqual(n.state, "paused")                              # en pausa vuelve al modo general
        n.ha = type("H", (), {"adb": lambda s, e: MOVISTAR.replace("state:started", "state:stopped"), "set_state": lambda s, e, st, a: pub.append((st, a))})()
        n.poll()
        self.assertEqual(n.state, "none")

    def test_foreground_audio_beats_a_paused_background_session(self):
        # Movistar (sin sesion) reproduce en primer plano mientras Spotify esta en pausa en segundo plano
        text = MOVISTAR.replace("state=PlaybackState {state=NONE(0), position=14802}", "state=PlaybackState {state=PAUSED(2), position=14802}")

        class FakeHA:
            def adb(self, entity): return text
            def set_state(self, e, s, a): pass

        n = np_mod.NowPlaying("e", ha=FakeHA(), fetch=lambda u: b'{"metas": []}', log=lambda m: None)
        n.poll()
        self.assertEqual((n.state, n.app, n.title), ("playing", "com.movistarplus.androidtv", ""))
        # si Movistar no reproduce (audio parado), se queda la pausa de Spotify: no hay barra
        n.ha = type("H", (), {"adb": lambda s, e: text.replace("state:started", "state:stopped"), "set_state": lambda s, e, st, a: None})()
        n.poll()
        self.assertEqual((n.state, n.app), ("paused", "com.spotify.tv.android"))
        # un background que SI reproduce y el primer plano sin audio: gana el que suena
        n.ha = type("H", (), {"adb": lambda s, e: text.replace("PAUSED(2)", "PLAYING(3)").replace("state:started", "state:stopped"), "set_state": lambda s, e, st, a: None})()
        n.poll()
        self.assertEqual((n.state, n.app), ("playing", "com.spotify.tv.android"))

    def test_foreground_from_adb_beats_ha(self):
        class FakeHA:
            def adb(self, entity): return MULTI + "\n===FG===\nFG=com.stremio.one\npackage:com.stremio.one uid:10026"
            def attr(self, entity, name): return "com.spotify.tv.android"       # HA desfasada
            def set_state(self, e, s, a): pass

        n = np_mod.NowPlaying("e", ha=FakeHA(), fetch=lambda u: b'{"metas": []}', foreground="media_player.x", log=lambda m: None)
        n.poll()
        self.assertEqual((n.app, n.state), ("com.stremio.one", "paused"))   # gana la app en primer plano segun ADB

class FootballTest(unittest.TestCase):
    PRESETS = {"6": {"n": "Fut", "seg": [{"col": [[6, 126, 0], [2, 80, 0], [4, 118, 0]]}]}}

    def test_palette_is_green_and_ordered(self):
        pal = fbm.football_palette(self.PRESETS)
        self.assertEqual(len(pal), 3)
        self.assertTrue(all(c[1] > c[0] and c[1] > c[2] or c == pal[2] for c in pal))      # verdes (el acento es verde palido)
        self.assertTrue(pal[1][1] > 150 and pal[1][0] < 80)                               # el principal es verde vivo
        self.assertEqual(fbm.football_palette({}), [tuple(c) for c in fbm.FALLBACK])       # sin preset: verde por defecto

    def test_active_truth_table(self):
        A = fbm.DEFAULT_APPS
        self.assertTrue(fbm.football_active(True, True, "com.movistarplus.androidtv", A))   # partido + Movistar sonando
        self.assertTrue(fbm.football_active(True, True, "com.dazn", A))
        self.assertFalse(fbm.football_active(True, True, "com.stremio.one", A))             # partido, pero ves otra cosa
        self.assertFalse(fbm.football_active(True, False, "com.movistarplus.androidtv", A)) # en pausa: no
        self.assertFalse(fbm.football_active(False, True, "com.movistarplus.androidtv", A)) # sin partido
        self.assertTrue(fbm.football_active(False, True, "com.stremio.one", A, manual=True))  # a mano, cualquier cosa sonando
        self.assertFalse(fbm.football_active(False, False, "", A, manual=True))             # a mano pero sin reproducir nada

    def test_calendar_window_margins_manual_and_all_day(self):
        utc = dtm.timezone.utc
        kick = dtm.datetime(2026, 12, 6, 15, 15, tzinfo=utc)
        ev = [{"start": {"dateTime": "2026-12-06T16:15:00+01:00"}, "end": {"dateTime": "2026-12-06T18:00:00+01:00"}, "summary": "Athletic - Real Madrid"},
              {"start": {"date": "2026-12-06"}, "end": {"date": "2026-12-07"}, "summary": "dia completo"}]

        class FakeHA:
            def __init__(self): self.pub, self.bool = [], "off"
            def state(self, e): return self.bool
            def calendar_events(self, cal, s, e): return ev
            def set_state(self, e, s, a): self.pub.append((s, a))

        ha = FakeHA()
        w = fbm.FootballWatcher(ha, ["calendar.real_madrid"], "input_boolean.tele_futbol", log=lambda m: None)
        for minutes, expected in ((-30, False), (-5, True), (0, True), (105, True), (125, True), (140, False)):   # fin = +105 min; margen 25 min
            w.refresh(kick + dtm.timedelta(minutes=minutes), mono=0.0)
            self.assertEqual(w.live, expected, minutes)
        w.refresh(kick + dtm.timedelta(minutes=-5), mono=0.0)
        self.assertEqual(w.match, "Athletic - Real Madrid")
        self.assertEqual(ha.pub[-1][1]["motivo"], "calendario")
        ha.bool = "on"
        w.refresh(kick + dtm.timedelta(minutes=300), mono=0.0)                              # fuera de partido pero a mano
        self.assertTrue(w.manual and w.on and not w.live)
        self.assertEqual(ha.pub[-1][1]["motivo"], "manual")

    def test_calendar_errors_do_not_crash(self):
        class FakeHA:
            def state(self, e): raise OSError("HA caido")
            def calendar_events(self, *a): raise OSError("sin calendario")
            def set_state(self, *a): pass

        w = fbm.FootballWatcher(FakeHA(), ["calendar.x"], "input_boolean.x", log=lambda m: None)
        w.refresh(dtm.datetime(2026, 12, 6, 15, 15, tzinfo=dtm.timezone.utc), mono=0.0)
        self.assertFalse(w.on)


class PackagingTest(unittest.TestCase):
    def test_every_module_is_copied_into_the_image(self):
        import os
        here = os.path.dirname(os.path.abspath(__file__))
        copy = [l for l in open(os.path.join(here, "Dockerfile")) if l.startswith("COPY") and ".py" in l][0].split()
        mods = {f for f in os.listdir(here) if f.endswith(".py") and not f.startswith("test_")}
        self.assertEqual(mods - set(copy), set())                  # falta algun .py en el COPY del Dockerfile


class AutopilotTest(unittest.TestCase):
    def test_priority_and_overrides(self):
        p = ap_mod.Autopilot(grace=120)
        self.assertEqual(p.update(0, "auto", "none", False, False), "off")          # arranque sin nada
        self.assertEqual(p.update(1, "auto", "playing", True, True), "tv")            # tele manda
        self.assertEqual(p.update(2, "auto", "none", True, True), "musica")           # vinilo o musica
        self.assertEqual(p.update(3, "auto", "paused", False, False), "general")      # pausa: encendida
        self.assertEqual(p.update(4, "encendida", "none", False, False), "general")   # override a encendida
        self.assertEqual(p.update(5, "apagada", "playing", True, True), "off")        # override a apagada manda sobre todo

    def test_day_keeps_it_off_except_overrides(self):
        p = ap_mod.Autopilot(grace=120)
        self.assertEqual(p.update(0, "auto", "playing", True, True, day=True), "off")         # de dia, aunque suene todo
        self.assertEqual(p.update(1, "encendida", "none", False, False, day=True), "general")  # el override manda
        self.assertEqual(p.update(2, "auto", "playing", False, False, day=False), "tv")        # de noche, normal

    def test_grace_before_turning_off(self):
        p = ap_mod.Autopilot(grace=120)
        p.update(0, "auto", "none", True, False)
        self.assertEqual(p.update(60, "auto", "none", False, False), "general")       # dentro del margen
        self.assertEqual(p.update(121, "auto", "none", False, False), "off")          # pasado el margen
        self.assertEqual(p.update(130, "auto", "none", True, False), "musica")        # vuelve a sonar

    def test_override_does_not_count_as_activity(self):
        p = ap_mod.Autopilot(grace=120)
        p.update(0, "encendida", "playing", True, True)
        self.assertEqual(p.update(1, "auto", "none", False, False), "off")            # nada sonaba en auto: sin margen


class VinylSourceTest(unittest.TestCase):
    def states(self, switch="on", sw_changed="2026-12-08T10:00:00", title="SKINNY", art="https://is1/img.jpg", art_changed="2026-12-08T10:00:20"):
        return [
            {"entity_id": "switch.tocadiscos", "state": switch, "last_changed": sw_changed, "attributes": {}},
            {"entity_id": "sensor.vinyl_listener_vinyl_title", "state": title, "last_changed": art_changed, "attributes": {}},
            {"entity_id": "sensor.vinyl_listener_vinyl_artist", "state": "Billie Eilish", "last_changed": art_changed, "attributes": {}},
            {"entity_id": "sensor.vinyl_listener_vinyl_album_art", "state": art, "last_changed": art_changed, "attributes": {}},
        ]

    def test_vinyl_playing_gives_cover_and_title(self):
        v = ms.pick_vinyl(self.states())
        self.assertEqual((v["title"], v["artist"], v["picture"], v["vinyl"]), ("SKINNY", "Billie Eilish", "https://is1/img.jpg", True))

    def test_switch_off_or_stale_or_idle_data(self):
        self.assertIsNone(ms.pick_vinyl(self.states(switch="off")))
        stale = ms.pick_vinyl(self.states(art_changed="2026-12-08T09:00:00"))          # identificado antes de poner el disco
        self.assertEqual((stale["title"], stale["picture"]), ("", ""))
        idle = ms.pick_vinyl(self.states(title="Idle", art="Idle"))
        self.assertEqual((idle["title"], idle["picture"]), ("", ""))

    def test_vinyl_wins_over_players_and_flags(self):
        from PIL import Image
        buf = io.BytesIO(); Image.new("RGB", (40, 40), (200, 30, 30)).save(buf, "PNG")

        class FakeHA:
            def states(self_): return VinylSourceTest.states(self) + [
                {"entity_id": "media_player.echo_pair", "state": "playing", "last_changed": "x",
                 "attributes": {"media_title": "Otra", "entity_picture": "/p"}}]
            def picture(self_, path): return buf.getvalue()

        src = ms.MusicSource(ha=FakeHA(), log=lambda m: None)
        src.poll()
        self.assertTrue(src.playing and src.vinyl and src.title == "SKINNY")
        self.assertTrue(all(c[0] > c[2] for c in src.palette))                      # caratula roja


class ApplyTest(unittest.TestCase):
    def test_tone_preset_id_follows_phase(self):
        t = tone_mod.PhaseTone(None, "h", log=lambda m: None)
        t._presets = {"7": {"n": "Dusk"}, "9": {"n": "Night"}, "x": {"n": "Dusk"}}
        t.phase = "dusk"
        self.assertEqual(t.preset_id(), 7)
        t.phase = "day"                                                             # sin preset Day: reserva Night
        self.assertEqual(t.preset_id(), 9)
        t._presets = {}
        self.assertIsNone(t.preset_id())

    def test_apply_effect_payloads(self):
        sent = []
        orig_set, orig_off = w.wled_set, w.wled_live_off
        w.wled_set = lambda host, payload: sent.append(payload) or True
        w.wled_live_off = lambda host: sent.append("live_off")
        try:
            class FakeTone:
                def preset_id(self): return 9
            class FakeHA:
                def state(self, e): return "20"
            self.assertTrue(w.apply_effect("h", "off", None, 30, None))
            w.apply_effect("h", "general", FakeTone(), 30, None)
            w.apply_effect("h", "musica", None, 30, None)
            w.apply_effect("h", "tv", None, 30, FakeHA())
        finally:
            w.wled_set, w.wled_live_off = orig_set, orig_off
        self.assertEqual(sent, ["live_off", {"on": False}, "live_off", {"on": True, "ps": 9},
                                {"on": True, "bri": 30}, {"on": True, "bri": 6}])    # 12*20/40 = 6

    def test_solar_bri_limits_and_errors(self):
        class H:
            def __init__(s, v): s.v = v
            def state(s, e):
                if s.v is None: raise OSError
                return s.v
        self.assertEqual(w.solar_bri(H("118")), 12)
        self.assertEqual(w.solar_bri(H("1")), 3)
        self.assertEqual(w.solar_bri(H(None)), 8)

    def test_applier_does_not_block_and_reports(self):
        import threading, time
        gate = threading.Event()
        a = w.Applier(lambda *x: gate.wait(2) or True)
        self.assertTrue(a.start())
        self.assertTrue(a.busy)
        self.assertFalse(a.start())                                                  # una orden a la vez
        gate.set()
        for _ in range(100):
            if not a.busy: break
            time.sleep(0.01)
        self.assertEqual((a.busy, a.ok), (False, True))

    def test_mode_select_new_overrides(self):
        for state, mode in (("Encendida", "encendida"), ("Apagada", "apagada"), ("Fútbol", "futbol"), ("Futbol", "futbol")):
            self.assertEqual(w.ModeSelect("e", fetch=lambda e, s=state: s).current(0.0), mode)



class EnforceOffTest(unittest.TestCase):
    def serve(self, on, live):
        import http.server, threading
        posts = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(s):
                body = json.dumps({"on": on} if s.path.endswith("state") else {"live": live}).encode()
                s.send_response(200); s.send_header("Content-Type", "application/json"); s.end_headers(); s.wfile.write(body)

            def do_POST(s):
                posts.append(json.loads(s.rfile.read(int(s.headers["Content-Length"]))))
                s.send_response(200); s.end_headers(); s.wfile.write(b"{}")

            def log_message(s, *a): pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        return f"127.0.0.1:{srv.server_port}", posts

    def test_turns_off_a_strip_left_on_without_ddp(self):
        host, posts = self.serve(on=True, live=False)
        self.assertTrue(w.enforce_off(host))
        self.assertEqual(posts, [{"on": False}])

    def test_leaves_alone_when_off_or_receiving_ddp_or_unreachable(self):
        for on, live in ((False, False), (True, True)):
            host, posts = self.serve(on=on, live=live)
            self.assertFalse(w.enforce_off(host))
            self.assertEqual(posts, [])
        self.assertFalse(w.enforce_off("127.0.0.1:9"))                            # nadie escucha


class BedroomGridTest(unittest.TestCase):
    def test_snake_mapping_is_a_bijection_and_matches_the_corners(self):
        idx = {bd.snake_index(r, x) for r in range(10) for x in range(85)}
        self.assertEqual(idx, set(range(850)))                                   # sin huecos ni repetidos
        self.assertEqual((bd.snake_index(0, 84), bd.snake_index(0, 0)), (0, 84))      # arriba: empieza a la derecha
        self.assertEqual((bd.snake_index(1, 0), bd.snake_index(1, 84)), (85, 169))    # la segunda fila vuelve
        self.assertEqual((bd.snake_index(9, 0), bd.snake_index(9, 84)), (765, 849))

    def test_grid_frame_places_pixels_and_leaves_the_spare_led_dark(self):
        px = [[(0, 0, 0)] * 85 for _ in range(10)]
        px[0][84] = (255, 0, 0)
        px[9][84] = (0, 0, 255)
        f = bd.grid_frame(px)
        self.assertEqual(len(f), 851 * 3)
        self.assertEqual(f[0:3], bytes((255, 0, 0)))                                  # LED 0 = arriba a la derecha
        self.assertEqual(f[849 * 3:850 * 3], bytes((0, 0, 255)))
        self.assertEqual(f[850 * 3:851 * 3], b"\0\0\0")

    def lit_rows(self, frame, thr=30):
        rows = set()
        for r in range(10):
            for x in range(85):
                i = bd.snake_index(r, x)
                if sum(frame[i * 3:i * 3 + 3]) > thr:
                    rows.add(r)
        return rows

    def test_fire_stays_above_the_hidden_rows_and_is_hotter_near_the_horizon(self):
        f = bd.FireGrid(hidden=3, seed=2)
        heat = [0.0] * 10
        for n in range(300):
            f.step(1 / 30)
            if n > 100:
                fr = f.frame()
                for r in range(10):
                    heat[r] += sum(sum(fr[bd.snake_index(r, x) * 3:bd.snake_index(r, x) * 3 + 3]) for x in range(85))
        self.assertTrue(all(heat[r] == 0 for r in (7, 8, 9)))                         # las 3 de abajo, tapadas: apagadas
        self.assertGreater(heat[6], heat[3])                                          # horizonte > mas arriba
        self.assertGreater(heat[3], heat[0])

    def test_spectrum_normalises_each_band(self):
        s = bd.Spectrum()
        fft = [200] + [5] * 15
        for _ in range(60):
            lv = s.update(fft, 0.03)
        self.assertGreater(lv[0], 0.9)
        self.assertLess(lv[5], 0.3)                                                    # banda floja con su suelo de referencia

    def test_music_grid_bars_follow_band_levels_across_the_width(self):
        lv = [1.0] * 4 + [0.0] * 12                                                    # graves fuertes: izquierda alta
        pal = [(10, 10, 10), (200, 40, 30), (250, 160, 120)]
        fr = bd.music_grid(lv, pal, 0.0)

        def column_height(x):
            return sum(1 for r in range(10) if sum(fr[bd.snake_index(r, x) * 3:bd.snake_index(r, x) * 3 + 3]) > 90)
        self.assertGreaterEqual(column_height(3), 6)                                   # columnas de la izquierda altas
        self.assertEqual(column_height(80), 0)                                         # derecha sin sonido
        self.assertEqual(self.lit_rows(fr, 90) & {7, 8, 9}, set())                     # filas tapadas, apagadas


if __name__ == "__main__":
    unittest.main()
