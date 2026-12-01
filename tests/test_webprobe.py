#!/usr/bin/env python3
"""
Tests de webprobe que no abren un navegador: los medios de una pestaña (`media`), el motor
`chrome` y los esquemas que ve el agente.

    .venv/bin/python -m unittest tests.test_webprobe -v

Necesitan `mcp` y `playwright` importables (el venv del repo); sin ellos se saltean. Las pruebas
con navegadores, cámara y micrófono no están acá: piden motores instalados y, la real, la cámara
del dueño.
"""

import asyncio
import importlib.util
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(REPO, "servers", "webprobe", "server.py")


def disponible(*modulos):
    return all(importlib.util.find_spec(m) for m in modulos)


@unittest.skipUnless(disponible("mcp", "playwright"), "faltan mcp/playwright (usar el venv)")
class TestWebprobeMedia(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        argv = sys.argv
        sys.argv = [SERVER, "--name", "test"]
        try:
            cls.g = runpy.run_path(SERVER, run_name="sonda")
        finally:
            sys.argv = argv

    def test_chrome_es_un_motor_de_la_familia_chromium(self):
        self.assertIn("chrome", self.g["_VALID_ENGINES"])
        self.assertEqual(set(self.g["_CHROMIUM_FAMILY"]), {"chromium", "chrome"})

    def test_media_string_es_atajo_para_los_dos(self):
        self.assertEqual(self.g["_norm_media"]("fake"),
                         {"camera": "fake", "microphone": "fake", "video_file": None, "audio_file": None})

    def test_lo_que_no_se_nombra_queda_en_none(self):
        m = self.g["_norm_media"]({"camera": "denied"})
        self.assertEqual((m["camera"], m["microphone"]), ("denied", "none"))

    def test_sin_media_la_tab_es_nativa(self):
        self.assertIsNone(self.g["_norm_media"](None))
        self.assertEqual(self.g["_media_tag"](None), "nativo")

    def test_modo_desconocido_falla_con_las_opciones(self):
        with self.assertRaisesRegex(RuntimeError, "none, fake, real, denied"):
            self.g["_norm_media"]({"camera": "virtual"})

    def test_archivo_solo_con_fake_y_existente(self):
        with tempfile.NamedTemporaryFile(suffix=".wav") as f:
            m = self.g["_norm_media"]({"microphone": "fake", "audio_file": f.name})
            self.assertEqual(m["audio_file"], f.name)
            self.assertIn("audio=", self.g["_media_tag"](m))
            with self.assertRaisesRegex(RuntimeError, "solo sirve con microphone='fake'"):
                self.g["_norm_media"]({"microphone": "real", "audio_file": f.name})
        with self.assertRaisesRegex(RuntimeError, "no existe"):
            self.g["_norm_media"]({"camera": "fake", "video_file": "/no/existe.mp4"})

    def test_lo_real_solo_en_chrome_o_chromium_headed(self):
        check = self.g["_media_check_real"]
        real = self.g["_norm_media"]({"camera": "real"})
        for engine in ("firefox", "webkit"):
            with self.assertRaisesRegex(RuntimeError, "browser='chrome'"):
                check(engine, real)
        state = self.g["_state"]
        headless = state.headless_current
        try:
            state.headless_current = True
            with self.assertRaisesRegex(RuntimeError, "headless shell"):
                check("chromium", real)
            state.headless_current = False
            check("chromium", real)
        finally:
            state.headless_current = headless
        check("chrome", real)
        self.assertEqual(check("firefox", self.g["_norm_media"]("fake")), [])

    def test_formatos_de_ffmpeg_con_dos_puntos_en_el_nombre(self):
        salida = (
            "[video4linux2,v4l2 @ 0x1] Compressed:       mjpeg :          Motion-JPEG : 1280x720 640x480\n"
            "[video4linux2,v4l2 @ 0x1] Raw       :     yuyv422 :           YUYV 4:2:2 : 640x480 1280x720\n")
        hecho = subprocess.CompletedProcess([], 1, stdout="", stderr=salida)
        with mock.patch.object(self.g["subprocess"], "run", return_value=hecho):
            fmts = self.g["_v4l2_formats"]("/dev/video0")
        self.assertEqual(fmts, ["mjpeg (Motion-JPEG) hasta 1280x720", "yuyv422 (YUYV 4:2:2) hasta 1280x720"])

    def test_esquemas_nuevos(self):
        tools = {t.name: t for t in asyncio.run(self.g["list_tools"]())}
        self.assertIn("media", tools["open_tab"].inputSchema["properties"])
        self.assertIn("chrome", tools["open_tab"].inputSchema["properties"]["browser"]["enum"])
        self.assertEqual(tools["set_media"].inputSchema["required"], ["media"])
        self.assertIn("probe", tools["media_devices"].inputSchema["properties"])
        for name in ("set_media", "media_devices"):
            self.assertIn(name, self.g["_DISPATCH"])


if __name__ == "__main__":
    unittest.main()
