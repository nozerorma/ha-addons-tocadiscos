"""Pruebas del puente: decodificador, geometria, suavizado, DDP. Sin red."""
import io
import json
import struct
import unittest

import nowplaying as np_mod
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


if __name__ == "__main__":
    unittest.main()
