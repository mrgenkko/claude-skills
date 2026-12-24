#!/usr/bin/env python3
"""Familias de skills (madre + hijas): el contrato de cada madre, su plantilla y el script que crea y revisa hijas."""
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKILLS = os.path.join(REPO, ".claude", "skills")
FAMILIAS = ("meshy", "blender")
sys.path.insert(0, os.path.join(SKILLS, "_comun"))
from familia import campo, frontmatter, leer, titulos  # noqa: E402


def cargar(madre):
    spec = importlib.util.spec_from_file_location(f"hija_{madre}", os.path.join(SKILLS, madre, "hija.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.FAMILIA


def callado(fn, *args):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        codigo = fn(*args)
    return codigo, out.getvalue()


def llena(f, madre_version=None):
    secciones = "".join(f"## {s}\nDicho.\n\n" for s in f.obligatorias)
    return (f"---\nname: {f.madre}-robot\ndescription: El robot del proyecto demo.\nmetadata:\n  hereda: {f.madre}\n"
            f"  madre: \"{madre_version or f.version()}\"\n---\n\n# {f.madre}-robot\n\n{secciones}## Decidido por el dueño\nNada.\n")


class Contrato(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.proyecto = os.path.join(self.tmp.name, "demo")
        os.makedirs(self.proyecto)

    def tearDown(self):
        self.tmp.cleanup()

    def escribir(self, f, texto, carpeta=None):
        ruta = os.path.join(self.proyecto, ".claude", "skills", carpeta or f"{f.madre}-robot", "SKILL.md")
        os.makedirs(os.path.dirname(ruta), exist_ok=True)
        with open(ruta, "w", encoding="utf-8") as fh:
            fh.write(texto)
        return ruta

    def cada(self):
        for madre in FAMILIAS:
            with self.subTest(madre=madre):
                yield cargar(madre)
            shutil.rmtree(os.path.join(self.proyecto, ".claude"), ignore_errors=True)

    def test_nueva_crea_y_enlaza(self):
        for f in self.cada():
            codigo, salida = callado(f.cmd_nueva, self.proyecto, "robot")
            self.assertEqual(codigo, 0, salida)
            texto = leer(os.path.join(self.proyecto, ".claude", "skills", f"{f.madre}-robot", "SKILL.md"))
            self.assertIn(f"name: {f.madre}-robot", texto)
            self.assertNotIn("{{", texto)
            self.assertEqual(campo(frontmatter(texto), "madre"), f.version())
            enlace = os.path.join(self.proyecto, ".claude", "skills", f.madre)
            if os.path.lexists(enlace):
                self.assertTrue(os.path.samefile(enlace, f.carpeta))
            self.assertEqual(callado(f.cmd_nueva, self.proyecto, "robot")[0], 1)

    def test_nueva_rechaza_nombres(self):
        for f in self.cada():
            self.assertEqual(callado(f.cmd_nueva, self.proyecto, "Robot Grande")[0], 2)
            self.assertEqual(callado(f.cmd_nueva, os.path.join(self.tmp.name, "no-existe"), "robot")[0], 2)

    def test_plantilla_recien_creada_no_pasa(self):
        for f in self.cada():
            callado(f.cmd_nueva, self.proyecto, "robot")
            errores, _ = f.revisar(f.hijas_de(self.proyecto)[0])
            self.assertTrue(any("description" in e for e in errores))
            for seccion in f.obligatorias:
                self.assertTrue(any(seccion in e for e in errores), seccion)
            self.assertEqual(callado(f.cmd_revisa, self.proyecto)[0], 1)

    def test_llena_pasa(self):
        for f in self.cada():
            errores, avisos = f.revisar(self.escribir(f, llena(f)))
            self.assertEqual(errores, [])
            self.assertTrue(any("enlazada" in a for a in avisos))
            self.assertEqual(callado(f.cmd_revisa, self.proyecto)[0], 0)

    def test_errores_de_contrato(self):
        for f in self.cada():
            base = llena(f)
            casos = {
                "hereda": base.replace(f"  hereda: {f.madre}\n", ""),
                "empezar": base.replace(f"name: {f.madre}-robot", "name: robot"),
                f.obligatorias[1]: base.replace(f"## {f.obligatorias[1]}\n", "## Otra cosa\n"),
                "es de la madre": base + f"\n## {f.de_la_madre[0]}\nCopiado.\n",
                "techo": base + "relleno\n" * f.techo,
            }
            for pista, texto in casos.items():
                errores, _ = f.revisar(self.escribir(f, texto))
                self.assertTrue(any(pista in e for e in errores), (pista, errores))
            errores, _ = f.revisar(self.escribir(f, base, carpeta=f"{f.madre}-otra"))
            self.assertTrue(any("no coinciden" in e for e in errores))
            self.assertEqual(f.revisar(self.escribir(f, "sin cabecera\n"))[0], ["no tiene frontmatter"])

    def test_el_techo_es_exacto(self):
        for f in self.cada():
            base = llena(f)
            justo = base + "relleno\n" * (f.techo - len(base.splitlines()))
            self.assertEqual(len(justo.splitlines()), f.techo)
            self.assertEqual(f.revisar(self.escribir(f, justo))[0], [])
            self.assertTrue(any("techo" in e for e in f.revisar(self.escribir(f, justo + "una más\n"))[0]))

    def test_un_bloque_de_codigo_no_cuenta_como_titulo(self):
        for f in self.cada():
            base = llena(f)
            con_comentario = base + f"\n```bash\n## {f.de_la_madre[0]}\nblender -b\n```\n"
            self.assertEqual(f.revisar(self.escribir(f, con_comentario))[0], [])
            falta = base.replace(f"## {f.obligatorias[1]}\n", "") + f"\n```bash\n## {f.obligatorias[1]}\n```\n"
            self.assertTrue(any(f.obligatorias[1] in e for e in f.revisar(self.escribir(f, falta))[0]))

    def test_nueva_sobre_una_carpeta_que_ya_existe(self):
        for f in self.cada():
            carpeta = os.path.join(self.proyecto, ".claude", "skills", f"{f.madre}-robot")
            os.makedirs(carpeta)
            with open(os.path.join(carpeta, "cadena.md"), "w", encoding="utf-8") as fh:
                fh.write("pasos\n")
            self.assertEqual(callado(f.cmd_nueva, self.proyecto, "robot")[0], 0)
            self.assertTrue(os.path.isfile(os.path.join(carpeta, "SKILL.md")))
            self.assertTrue(os.path.isfile(os.path.join(carpeta, "cadena.md")))

    def test_una_hija_no_pasa_por_la_de_otra_madre(self):
        meshy, blender = cargar("meshy"), cargar("blender")
        ruta = self.escribir(meshy, llena(meshy))
        self.assertEqual(blender.hijas_de(self.proyecto), [])
        self.assertTrue(any("empezar" in e for e in blender.revisar(ruta)[0]))

    def test_aviso_si_una_seccion_opcional_sigue_de_plantilla(self):
        for f in self.cada():
            texto = llena(f) + "\n## Aprendido aquí\nPOR LLENAR, o borra la sección.\n"
            errores, avisos = f.revisar(self.escribir(f, texto))
            self.assertEqual(errores, [])
            self.assertTrue(any("Aprendido aquí" in a for a in avisos))

    def test_aviso_de_version(self):
        for f in self.cada():
            _, avisos = f.revisar(self.escribir(f, llena(f, "0.0.1")))
            self.assertTrue(any("0.0.1" in a for a in avisos))

    def test_sin_hijas(self):
        for f in self.cada():
            self.assertEqual(callado(f.cmd_revisa, self.proyecto)[0], 1)


class Madres(unittest.TestCase):
    def test_version_nombre_y_tamano(self):
        for madre in FAMILIAS:
            with self.subTest(madre=madre):
                f = cargar(madre)
                texto = leer(os.path.join(f.carpeta, "SKILL.md"))
                self.assertRegex(f.version() or "", r"^\d+\.\d+\.\d+$")
                self.assertEqual(campo(frontmatter(texto), "name"), madre)
                self.assertLess(texto.count("\n"), 500)

    def test_las_secciones_reservadas_existen_en_la_madre(self):
        for madre in FAMILIAS:
            with self.subTest(madre=madre):
                f = cargar(madre)
                tt = titulos(leer(os.path.join(f.carpeta, "SKILL.md")))
                for seccion in f.de_la_madre:
                    self.assertIn(seccion, tt)

    def test_la_plantilla_cumple_el_contrato(self):
        for madre in FAMILIAS:
            with self.subTest(madre=madre):
                f = cargar(madre)
                plantilla = leer(os.path.join(f.carpeta, "plantilla-hija.md"))
                tt = titulos(plantilla)
                for seccion in f.obligatorias:
                    self.assertIn(seccion, tt)
                for seccion in f.de_la_madre:
                    self.assertNotIn(seccion, tt)
                self.assertIn(f"hereda: {madre}", plantilla)
                self.assertLess(plantilla.count("\n"), f.techo)

    def test_lo_que_citan_existe(self):
        for madre in FAMILIAS:
            carpeta = os.path.join(SKILLS, madre)
            for raiz, _, archivos in os.walk(carpeta):
                for archivo in (a for a in archivos if a.endswith(".md")):
                    with self.subTest(archivo=os.path.join(madre, archivo)):
                        texto = leer(os.path.join(raiz, archivo))
                        for enlace in re.findall(r"\]\(([^)#:]+)\)", texto):
                            if archivo != "plantilla-hija.md":
                                self.assertTrue(os.path.exists(os.path.join(raiz, enlace)), enlace)
                        for ruta in re.findall(r"Mrgenkko Skills/([\w./-]+\.(?:py|md|sh))", texto):
                            self.assertTrue(os.path.exists(os.path.join(REPO, ruta)), ruta)

    def test_hija_py_corre_por_consola(self):
        for madre in FAMILIAS:
            with self.subTest(madre=madre):
                r = subprocess.run([sys.executable, os.path.join(SKILLS, madre, "hija.py"), "revisa", os.path.join(REPO, "tests")],
                                   capture_output=True, text=True)
                self.assertEqual(r.returncode, 1)
                self.assertIn(f"no hay hijas `{madre}-*`", r.stdout)


@unittest.skipUnless(shutil.which("blender"), "sin Blender en el PATH")
class Salud(unittest.TestCase):
    SCRIPT = os.path.join(SKILLS, "blender", "scripts", "salud.py")
    CONTROL = os.path.join(SKILLS, "blender", "scripts", "control.py")

    def blender(self, *args):
        return subprocess.run(["blender", "-b", "--factory-startup", "--python-exit-code", "9", *args],
                              capture_output=True, text=True, timeout=120)

    def test_escena_de_fabrica_sana(self):
        r = self.blender("--python", self.SCRIPT, "--", "--estricto")
        self.assertEqual(r.returncode, 0, r.stdout[-400:])
        self.assertRegex(r.stdout, r"Cube\s+0\s+6\s+0\s+0\s+0\s+0")
        self.assertIn("mallas con problema: ninguna", r.stdout)

    def test_inventario_y_json_a_archivo(self):
        with tempfile.TemporaryDirectory() as tmp:
            ficha = os.path.join(tmp, "ficha.json")
            r = self.blender("--python", self.SCRIPT, "--", "--inventario", "--json", ficha)
            self.assertEqual(r.returncode, 0, r.stdout[-400:])
            self.assertIn("cámara activa: Camera", r.stdout)
            with open(ficha, encoding="utf-8") as fh:
                d = json.load(fh)
            self.assertEqual(d["escena"]["objetos"]["MESH"], 1)
            self.assertEqual(d["mallas"][0]["quads"], 6)

    def test_opcion_desconocida_sale_con_2(self):
        self.assertEqual(self.blender("--python", self.SCRIPT, "--", "--estrcto").returncode, 2)
        self.assertEqual(self.blender("--python", self.SCRIPT, "--", "--json").returncode, 2)

    def test_imagen_de_control(self):
        with tempfile.TemporaryDirectory() as tmp:
            png = os.path.join(tmp, "control.png")
            r = self.blender("--python", self.CONTROL, "--", png, "tres-cuartos", "64", "2")
            self.assertEqual(r.returncode, 0, r.stdout[-400:])
            self.assertIn("· CPU", r.stdout)
            with open(png, "rb") as fh:
                self.assertEqual(fh.read(8), b"\x89PNG\r\n\x1a\n")
            self.assertNotEqual(self.blender("--python", self.CONTROL, "--", png, "de-cabeza").returncode, 0)
            sin_png = self.blender("--python", self.CONTROL, "--", os.path.join(tmp, "otra"), "frente", "64", "1")
            self.assertNotEqual(sin_png.returncode, 0)
            self.assertFalse(os.path.exists(os.path.join(tmp, "otra.png")))
            self.assertNotEqual(self.blender("--python", self.CONTROL).returncode, 0)

    def test_estricto_falla_con_un_vertice_suelto(self):
        with tempfile.TemporaryDirectory() as tmp:
            roto = os.path.join(tmp, "roto.blend")
            arma = ("import bpy, bmesh; o = bpy.data.objects['Cube']; bm = bmesh.new(); bm.from_mesh(o.data); "
                    f"bm.verts.new((5, 5, 5)); bm.to_mesh(o.data); bm.free(); bpy.ops.wm.save_as_mainfile(filepath={roto!r})")
            self.assertEqual(self.blender("--python-expr", arma).returncode, 0)
            self.assertEqual(self.blender(roto, "--python", self.SCRIPT).returncode, 0)
            r = self.blender(roto, "--python", self.SCRIPT, "--", "--estricto")
            self.assertEqual(r.returncode, 1)
            self.assertIn("mallas con problema: Cube", r.stdout)


if __name__ == "__main__":
    unittest.main()
