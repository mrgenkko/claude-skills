#!/usr/bin/env python3
"""
Tests del MCP codex (deployed/codex/server.py) — sin red ni cuota: usan un `codex` falso.

    .venv/bin/python -m unittest discover -s scripts -p "test_*.py" -v

Necesitan `mcp` (el server lo importa); con un Python sin él se saltean. El `codex`
falso es un script que anota su argv y su cwd y responde el JSONL que se le pida.

Los casos que sostienen el diseño:

- test_reply_corre_en_el_cwd_del_thread: `codex exec resume` no acepta -C y corre
  en el cwd del proceso; si el server no lo lanza desde el cwd guardado, el agente
  se despierta en otro directorio.
- test_reedicion_de_un_archivo_ya_modificado: la línea de `git status` no cambia,
  y sin el hash el server diría «ningún archivo cambió».
- test_turno_fallido_no_abre_thread: un modelo fuera del plan devuelve thread_id
  igual; no puede quedar en el índice como una conversación.
"""

import asyncio
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SERVER = REPO / "deployed" / "codex" / "server.py"
HAY_MCP = importlib.util.find_spec("mcp") is not None

FAKE = textwrap.dedent("""\
    import json, os, sys
    from pathlib import Path
    estado = Path(os.environ["FAKE_DIR"])
    with open(estado / "llamadas.jsonl", "a") as f:
        f.write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd(),
                            "stdin": sys.stdin.read()}) + "\\n")
    editar = estado / "editar"
    if editar.exists():
        destino = Path(editar.read_text())
        destino.write_text(destino.read_text() + "# editado\\n")
    sys.stdout.write((estado / "salida.jsonl").read_text())
    """)


def eventos(thread_id="t-1", texto="hola", completo=True, error=None):
    lineas = [{"type": "thread.started", "thread_id": thread_id}, {"type": "turn.started"}]
    if error:
        lineas.append({"type": "error", "message": json.dumps({"error": {"message": error}})})
        lineas.append({"type": "turn.failed", "error": {"message": json.dumps({"error": {"message": error}})}})
    else:
        lineas.append({"type": "item.completed", "item": {"type": "agent_message", "text": texto}})
    if completo and not error:
        lineas.append({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 2}})
    return "\n".join(json.dumps(l) for l in lineas) + "\n"


def cargar(state_dir, *flags):
    viejo = sys.argv
    sys.argv = [str(SERVER), f"--state-dir={state_dir}", *flags]
    try:
        spec = importlib.util.spec_from_file_location(f"codex_server_{id(flags)}", SERVER)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        sys.argv = viejo
    return mod


@unittest.skipUnless(HAY_MCP, "falta el paquete mcp")
class Base(unittest.TestCase):
    flags = ()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.fake_dir = self.dir / "fake"
        self.fake_dir.mkdir()
        # Wrapper sh: la ruta del venv tiene un espacio y un shebang no lo admite.
        (self.dir / "fake.py").write_text(FAKE)
        fake = self.dir / "codex"
        fake.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{self.dir / "fake.py"}" "$@"\n')
        fake.chmod(0o755)
        os.environ["FAKE_DIR"] = str(self.fake_dir)
        self.salida(eventos())
        self.mod = cargar(self.dir / "state", *self.flags)
        self.mod.CODEX = fake
        self.mod.CODEX_HOME = self.dir / "codex-home"

    def tearDown(self):
        os.environ.pop("FAKE_DIR", None)
        self.tmp.cleanup()

    def salida(self, texto):
        (self.fake_dir / "salida.jsonl").write_text(texto)

    def llamadas(self):
        ruta = self.fake_dir / "llamadas.jsonl"
        return [json.loads(l) for l in ruta.read_text().splitlines()] if ruta.exists() else []

    def llamar(self, tool, **a):
        return asyncio.run(self.mod.call_tool(tool, a))[0].text


class Comando(Base):
    def test_prompt_por_stdin_e_imagenes_al_final(self):
        cmd = self.mod.armar_comando([], "m", "low", "read-only", False, imagenes=["/a.png", "/b.png"])
        self.assertEqual(cmd[-5:], ["-", "-i", "/a.png", "-i", "/b.png"])

    def test_explicito_y_sin_config_del_usuario(self):
        cmd = self.mod.armar_comando([], "gpt-x", "high", "read-only", True)
        self.assertIn("--ignore-user-config", cmd)
        self.assertEqual(cmd[cmd.index("-m") + 1], "gpt-x")
        self.assertIn("model_reasoning_effort=high", cmd)
        self.assertIn('web_search="live"', cmd)
        self.assertNotIn("approval_policy", " ".join(cmd))

    def test_conectores_encendidos_por_defecto(self):
        self.assertNotIn("--disable", self.mod.armar_comando([], "m", "low", "read-only", False))
        cmd = self.mod.armar_comando([], "m", "low", "read-only", False, conectores=False)
        self.assertEqual(cmd[cmd.index("--disable") + 1], "apps")

    def test_defaults_luna_en_low(self):
        self.assertEqual((self.mod.MODELO_DEFAULT, self.mod.ESFUERZO_DEFAULT), ("gpt-6-luna", "low"))


class Eventos(Base):
    def test_respuesta_acciones_y_aviso_no_fatal(self):
        texto = "\n".join(json.dumps(e) for e in [
            {"type": "thread.started", "thread_id": "t"},
            {"type": "item.completed", "item": {"type": "error", "message": "Model metadata not found"}},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "voy"}},
            {"type": "item.completed", "item": {"type": "command_execution", "command": "ls", "exit_code": 0}},
            {"type": "item.completed", "item": {"type": "file_change", "changes": [{"path": "a.py", "kind": "update"}]}},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "listo"}},
            {"type": "turn.completed", "usage": {}},
        ])
        e = self.mod.parsear_eventos(texto)
        self.assertEqual(e["mensajes"][-1], "listo")
        self.assertEqual(e["acciones"], ["$ ls → exit 0", "update a.py"])
        self.assertEqual(e["errores"], [])
        self.assertTrue(e["completo"])

    def test_error_de_api_desanidado_y_sin_duplicar(self):
        e = self.mod.parsear_eventos(eventos(error="The 'x' model is not supported"))
        self.assertEqual(e["errores"], ["The 'x' model is not supported"])
        self.assertIn("models", self.mod._pista(e["errores"]))


class Threads(Base):
    def test_ask_reply_hereda_y_cuenta_turnos(self):
        self.llamar("ask", prompt="primero", model="gpt-5.6-terra", effort="medium")
        self.llamar("reply", thread_id="t-1", prompt="segundo")
        primera, segunda = self.llamadas()
        self.assertEqual(segunda["argv"][:3], ["exec", "resume", "t-1"])
        self.assertEqual(segunda["argv"][segunda["argv"].index("-m") + 1], "gpt-5.6-terra")
        self.assertEqual(segunda["stdin"], "segundo")
        t = self.mod.leer_indice()["t-1"]
        self.assertEqual((t["turns"], t["title"], t["mode"]), (2, "primero", "chat"))
        self.assertEqual(primera["cwd"], str(self.mod.CHAT_DIR))

    def test_reply_corre_en_el_cwd_del_thread(self):
        proyecto = self.dir / "proyecto"
        proyecto.mkdir()
        self.llamar("ask", prompt="leé", cwd=str(proyecto))
        self.llamar("reply", thread_id="t-1", prompt="y ahora")
        primera, segunda = self.llamadas()
        self.assertIn("-C", primera["argv"])
        self.assertNotIn("-C", segunda["argv"])
        self.assertEqual(segunda["cwd"], str(proyecto.resolve()))
        self.assertTrue(primera["stdin"].startswith("[Entorno]"))
        self.assertEqual(segunda["stdin"], "y ahora")

    def test_thread_ajeno_toma_el_cwd_del_registro(self):
        proyecto = self.dir / "ajeno"
        proyecto.mkdir()
        registro = self.mod.CODEX_HOME / "sessions/2026/10/20/rollout-x-t-9.jsonl"
        registro.parent.mkdir(parents=True)
        registro.write_text(json.dumps({"type": "session_meta", "payload": {"cwd": str(proyecto)}}) + "\n")
        self.salida(eventos(thread_id="t-9"))
        self.llamar("reply", thread_id="t-9", prompt="hola")
        self.assertEqual(self.llamadas()[0]["cwd"], str(proyecto.resolve()))

    def test_apps_false_lo_hereda_el_thread(self):
        self.llamar("ask", prompt="base", apps=False)
        self.llamar("reply", thread_id="t-1", prompt="sigue")
        self.llamar("reply", thread_id="t-1", prompt="ahora con todo", apps=True)
        uno, dos, tres = (l["argv"] for l in self.llamadas())
        self.assertIn("--disable", uno)
        self.assertIn("--disable", dos)
        self.assertNotIn("--disable", tres)

    def test_thread_ajeno_del_modo_chat_no_lleva_preambulo(self):
        self.mod.CHAT_DIR.mkdir(parents=True)
        registro = self.mod.CODEX_HOME / "sessions/2026/10/20/rollout-x-t-8.jsonl"
        registro.parent.mkdir(parents=True)
        registro.write_text(json.dumps({"type": "session_meta", "payload": {"cwd": str(self.mod.CHAT_DIR)}}) + "\n")
        self.salida(eventos(thread_id="t-8"))
        self.llamar("reply", thread_id="t-8", prompt="hola")
        self.assertEqual(self.llamadas()[0]["stdin"], "hola")
        self.assertEqual(self.mod.leer_indice()["t-8"]["mode"], "chat")

    def test_thread_desconocido(self):
        self.assertIn("no conozco el thread", self.llamar("reply", thread_id="nada", prompt="x"))

    def test_turno_fallido_no_abre_thread(self):
        self.salida(eventos(error="not supported"))
        texto = self.llamar("ask", prompt="hola", model="gpt-6-astra")
        self.assertTrue(texto.startswith("[error] not supported"))
        self.assertEqual(self.mod.leer_indice(), {})

    def test_fork_registra_el_padre(self):
        self.llamar("ask", prompt="base")
        self.salida(eventos(thread_id="t-2"))
        self.llamar("fork", thread_id="t-1", prompt="rama")
        self.assertEqual(self.llamadas()[1]["argv"][:3], ["exec", "fork", "t-1"])
        self.assertEqual(self.mod.leer_indice()["t-2"]["parent"], "t-1")


class Review(Base):
    def test_sin_prompt_usa_el_flag(self):
        self.llamar("review", cwd=str(self.dir), base="master")
        argv = self.llamadas()[0]["argv"]
        self.assertEqual(argv[argv.index("--base") + 1], "master")
        self.assertNotIn("-", argv)

    def test_con_prompt_el_objetivo_va_en_el_texto(self):
        self.llamar("review", cwd=str(self.dir), commit="abc123", prompt="foco en seguridad")
        llamada = self.llamadas()[0]
        for flag in ("--uncommitted", "--base", "--commit"):
            self.assertNotIn(flag, llamada["argv"])
        self.assertEqual(llamada["argv"][-1], "-")
        self.assertEqual(llamada["stdin"], "Revisá el commit abc123.\n\nfoco en seguridad")


class Robustez(Base):
    def test_timeout_mata_tambien_a_los_hijos(self):
        # El nieto hereda los pipes: si solo muere el padre, communicate() no vuelve nunca.
        cmd = [sys.executable, "-c",
               "import subprocess, time; subprocess.Popen(['sleep', '60']); time.sleep(60)"]
        t0 = time.monotonic()
        _out, err, _rc, _s = asyncio.run(self.mod.correr(cmd, "", self.dir, 1))
        self.assertLess(time.monotonic() - t0, 15)
        self.assertIn("[timeout]", err)

    def test_sin_codex_no_revienta(self):
        self.mod.CODEX = None
        for tool, a in (("models", {}), ("forget", {"thread_id": "t"}), ("review", {"cwd": str(self.dir)})):
            with self.subTest(tool=tool):
                self.assertIn("no encontré Codex", self.llamar(tool, **a))


class Gate(Base):
    def test_workspace_write_bloqueado_sin_allow_write(self):
        texto = self.llamar("ask", prompt="x", cwd=str(self.dir), sandbox="workspace-write")
        self.assertIn("Bloqueado", texto)
        self.assertEqual(self.llamadas(), [])

    def test_danger_full_access_no_tiene_opt_in(self):
        self.assertIn("sandbox inválido", self.llamar("ask", prompt="x", sandbox="danger-full-access"))


class Verificacion(Base):
    flags = ("--allow-write",)

    def setUp(self):
        super().setUp()
        self.repo = self.dir / "repo"
        self.repo.mkdir()
        git = lambda *a: subprocess.run(["git", "-C", str(self.repo), *a], check=True, capture_output=True)
        git("init", "-q")
        (self.repo / "calc.py").write_text("x = 1\n")
        git("add", ".")
        git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")

    def pedir(self):
        return self.llamar("ask", prompt="editá", cwd=str(self.repo), sandbox="workspace-write")

    def test_dice_que_edito_pero_no_edito(self):
        self.assertIn("ningún archivo cambió", self.pedir())

    def test_edicion_real(self):
        (self.fake_dir / "editar").write_text(str(self.repo / "calc.py"))
        self.assertIn("M calc.py", self.pedir())

    def test_reedicion_de_un_archivo_ya_modificado(self):
        (self.repo / "calc.py").write_text("x = 2\n")
        (self.fake_dir / "editar").write_text(str(self.repo / "calc.py"))
        self.assertIn(" M calc.py", self.pedir().split("cambios (git status):")[1])

    def test_ruta_con_tilde_ya_modificada(self):
        # Sin -z git la escapa ("dise\303\261o.md"), no se puede abrir y el cambio no se ve.
        diseno = self.repo / "diseño.md"
        diseno.write_text("v1\n")
        (self.fake_dir / "editar").write_text(str(diseno))
        self.assertIn("diseño.md", self.pedir().split("cambios (git status):")[1])

    def test_fuera_de_git_avisa(self):
        afuera = self.dir / "suelto"
        afuera.mkdir()
        texto = self.llamar("ask", prompt="x", cwd=str(afuera), sandbox="workspace-write")
        self.assertIn("no es un repo git", texto)


if __name__ == "__main__":
    unittest.main()
