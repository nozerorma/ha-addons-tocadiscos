"""Pruebas del puente: decodificador, geometria, suavizado, DDP. Sin red."""
import struct
import unittest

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


if __name__ == "__main__":
    unittest.main()
