"""Familias de skills: una madre genérica y sus hijas por proyecto. Crea una hija y revisa que cumpla el contrato.

Cada madre trae un `hija.py` de pocas líneas que declara su contrato y llama a `Familia(...).main()`.
"""
import argparse
import glob
import os
import re

TECHO = 200
PENDIENTE = "POR LLENAR"


def leer(ruta):
    with open(ruta, encoding="utf-8") as f:
        return f.read()


def frontmatter(texto):
    m = re.match(r"---\r?\n(.*?)\r?\n---\r?\n", texto, re.S)
    return m.group(1) if m else None


def campo(fm, clave):
    m = re.search(rf'^\s*{clave}:\s*"?([^"\r\n]*?)"?\s*$', fm or "", re.M)
    return m.group(1) if m else None


def sin_bloques(texto):
    """El texto sin sus bloques de código: un `## comentario` de shell no es un título."""
    return re.sub(r"^(```|~~~).*?^\1[^\n]*$", "", texto, flags=re.M | re.S)


def titulos(texto):
    return [m.group(1).strip() for m in re.finditer(r"^##\s+(.+)$", sin_bloques(texto), re.M)]


class Familia:
    def __init__(self, carpeta, obligatorias, de_la_madre, techo=TECHO):
        self.carpeta = os.path.realpath(carpeta)
        self.madre = os.path.basename(self.carpeta)
        self.obligatorias, self.de_la_madre, self.techo = tuple(obligatorias), tuple(de_la_madre), techo

    def version(self):
        return campo(frontmatter(leer(os.path.join(self.carpeta, "SKILL.md"))), "version")

    def revisar(self, ruta):
        """Devuelve (errores, avisos) de un SKILL.md de hija."""
        texto = leer(ruta)
        carpeta = os.path.basename(os.path.dirname(os.path.abspath(ruta)))
        fm = frontmatter(texto)
        if fm is None:
            return ["no tiene frontmatter"], []
        errores, avisos = [], []
        partes = re.split(r"^##\s+(.+)$", sin_bloques(texto[len(fm):]), flags=re.M)
        nombre = campo(fm, "name")
        if not nombre or not nombre.startswith(self.madre + "-"):
            errores.append(f"`name` debe empezar por `{self.madre}-` (tiene {nombre!r})")
        elif nombre != carpeta:
            errores.append(f"`name` ({nombre}) y la carpeta ({carpeta}) no coinciden")
        if campo(fm, "hereda") != self.madre:
            errores.append(f"falta `hereda: {self.madre}` en `metadata`")
        tt = titulos(texto)
        errores += [f"falta la sección «{s}»" for s in self.obligatorias if s not in tt]
        errores += [f"la sección «{s}» es de la madre: aquí sobra" for s in self.de_la_madre if s in tt]
        if PENDIENTE in fm:
            errores.append(f"la `description` sigue en «{PENDIENTE}»: sin ella la hija no se dispara")
        sin_llenar = [t.strip() for t, c in zip(partes[1::2], partes[2::2]) if PENDIENTE in c and t.strip() in self.obligatorias]
        errores += [f"la sección «{s}» sigue en «{PENDIENTE}»" for s in sin_llenar]
        de_plantilla = [t.strip() for t, c in zip(partes[1::2], partes[2::2]) if PENDIENTE in c and t.strip() not in self.obligatorias]
        avisos += [f"la sección «{s}» sigue con el texto de la plantilla: llénala o bórrala" for s in de_plantilla]
        lineas = len(texto.splitlines())
        if lineas > self.techo:
            errores.append(f"{lineas} líneas (techo {self.techo}): la cadena o la crónica van en un archivo al lado")
        actual, vista = self.version(), campo(fm, "madre")
        if vista != actual:
            avisos.append(f"se escribió contra la madre {vista or '?'} y la madre va en {actual}: reléela y actualiza `madre`")
        if "Decidido por el dueño" not in tt:
            avisos.append("no tiene «Decidido por el dueño»")
        hermana = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(ruta))), self.madre)
        if not os.path.exists(os.path.join(hermana, "SKILL.md")):
            avisos.append(f"la madre no está enlazada junto a la hija ({hermana})")
        return errores, avisos

    def hijas_de(self, ruta):
        if os.path.isfile(ruta):
            return [ruta]
        directa = os.path.join(ruta, "SKILL.md")
        if os.path.isfile(directa):
            return [directa]
        return sorted(glob.glob(os.path.join(ruta, ".claude", "skills", self.madre + "-*", "SKILL.md")))

    def cmd_revisa(self, ruta):
        rutas = self.hijas_de(ruta)
        if not rutas:
            print(f"{ruta}: no hay hijas `{self.madre}-*`")
            return 1
        mal = 0
        for r in rutas:
            errores, avisos = self.revisar(r)
            print(f"{r}: {'bien' if not errores else str(len(errores)) + ' error(es)'}")
            for e in errores:
                print(f"  ERROR  {e}")
            for a in avisos:
                print(f"  aviso  {a}")
            mal += bool(errores)
        return 1 if mal else 0

    def cmd_nueva(self, proyecto, pieza):
        if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", pieza):
            print("la pieza va en minúsculas, con guiones: `suri`, `callejon-login`")
            return 2
        if not os.path.isdir(proyecto):
            print(f"{proyecto}: no es una carpeta")
            return 2
        skills = os.path.join(os.path.abspath(proyecto), ".claude", "skills")
        destino = os.path.join(skills, f"{self.madre}-{pieza}", "SKILL.md")
        if os.path.exists(destino):
            print(f"{destino} ya existe: no se pisa")
            return 1
        os.makedirs(os.path.dirname(destino), exist_ok=True)
        texto = leer(os.path.join(self.carpeta, "plantilla-hija.md"))
        for clave, valor in (("pieza", pieza), ("proyecto", os.path.basename(os.path.abspath(proyecto))), ("madre", self.version())):
            texto = texto.replace("{{" + clave + "}}", valor)
        with open(destino, "w", encoding="utf-8", newline="\n") as f:
            f.write(texto)
        print(f"creada {destino}")
        enlace = os.path.join(skills, self.madre)
        if os.path.lexists(enlace):
            print(f"la madre ya está en {enlace}")
        else:
            try:
                os.symlink(self.carpeta, enlace, target_is_directory=True)
                print(f"madre enlazada en {enlace}")
            except OSError as e:
                print(f"no se pudo enlazar la madre ({e}); a mano: ln -s \"{self.carpeta}\" \"{enlace}\"")
        print(f"llena lo que dice «{PENDIENTE}» y corre: hija.py revisa \"{destino}\"")
        return 0

    def main(self, argv=None):
        ap = argparse.ArgumentParser(description=f"Hijas de la skill `{self.madre}`: crear desde la plantilla y revisar el contrato.")
        sub = ap.add_subparsers(dest="cmd", required=True)
        n = sub.add_parser("nueva", help="crea .claude/skills/<madre>-<pieza>/ en el proyecto y enlaza la madre")
        n.add_argument("proyecto")
        n.add_argument("pieza")
        r = sub.add_parser("revisa", help="un proyecto, una carpeta de hija o un SKILL.md")
        r.add_argument("ruta")
        a = ap.parse_args(argv)
        return self.cmd_nueva(a.proyecto, a.pieza) if a.cmd == "nueva" else self.cmd_revisa(a.ruta)
