#!/usr/bin/env python3
"""
Añade al corpus del chatbot (`kb.jsonl`) el estado canónico del libro: `estado.json`.

Por qué existe: la KB de pi-knowledge excluye `estado.json` a propósito, y por eso el
agente público no podía contestar a «¿cuántos capítulos están escritos y cuántas palabras
suman?» — el dato no estaba en lo que indexa, no era un problema de recuperación. Subir
`CHAT_TOP` no lo arregla; esto sí.

`estado.json` está versionado en el repositorio de la obra, así que el fragmento respeta
la regla del chatbot: cada respuesta se puede comprobar en el repositorio público.

Es idempotente: quita el fragmento sintético anterior y escribe el nuevo, de modo que se
puede ejecutar después de cada refresco del corpus sin acumular duplicados.

Uso:
    python3 herramientas/anadir_estado.py [kb.jsonl] [estado.json]

Después, si quieres citar con líneas correctas, el fragmento declara `estado.json:1-N`,
donde N es el número de líneas reales del fichero.
"""
import json
import sys
from pathlib import Path

AQUI = Path(__file__).resolve().parent.parent
KB = Path(sys.argv[1]) if len(sys.argv) > 1 else AQUI / "kb.jsonl"
ESTADO = Path(sys.argv[2]) if len(sys.argv) > 2 else Path.home() / "los-archivos" / "estado.json"
FILE_PATH = "estado.json"


def resumen(d: dict) -> str:
    """Prosa con las cifras, para que casen las palabras de la pregunta: «capítulos»,
    «escritos», «palabras»."""
    partes = []
    for p in d.get("partes") or []:
        partes.append(
            f"Parte {p.get('id')} «{p.get('titulo')}»: {p.get('escritos', 0)} de "
            f"{p.get('capitulos', 0)} capítulos escritos, {p.get('palabras', 0)} palabras "
            f"de un presupuesto de {p.get('presupuesto', 0)}."
        )
    return "\n".join(
        [
            f"Estado canónico del libro «{d.get('libro')}» (estado.json, lo genera el kit).",
            "",
            f"Capítulos escritos: {d.get('escritos')} de {d.get('capitulos')}.",
            f"Palabras escritas: {d.get('palabras')} de un objetivo de referencia de "
            f"{d.get('objetivo_palabras')} (método de conteo: {d.get('metodo_conteo')}, "
            f"tolerancia {d.get('tolerancia')}).",
            f"Capítulos pendientes: {int(d.get('capitulos', 0)) - int(d.get('escritos', 0))}.",
            "",
        ]
        + partes
    )


def main():
    if not KB.exists():
        raise SystemExit(f"No existe el corpus: {KB}")
    if not ESTADO.exists():
        raise SystemExit(f"No existe el estado: {ESTADO}")

    estado = json.loads(ESTADO.read_text(encoding="utf-8"))
    texto = ESTADO.read_text(encoding="utf-8")
    lineas_estado = texto.splitlines()

    # Solo la cabecera del JSON: los campos de arriba y `partes`. El bloque `detalle`
    # (capítulo a capítulo) son más de 1.200 líneas y, dentro de un fragmento, diluye los
    # términos que importan y encarece el prompt: 25 KB por fragmento son ~6.400 tokens.
    corte = next(
        (n for n, l in enumerate(lineas_estado, 1) if l.strip().startswith('"detalle"')),
        len(lineas_estado) + 1,
    )
    n_lineas = corte - 1
    cabecera_json = "\n".join(lineas_estado[:n_lineas]).rstrip().rstrip(",")

    lineas = [l for l in KB.read_text(encoding="utf-8").splitlines() if l.strip()]
    cabecera = json.loads(lineas[0])
    previos = len(lineas) - 1

    # Fuera el fragmento sintético anterior (idempotencia) y cualquier otro de estado.json.
    quedan, quitados = [lineas[0]], 0
    for linea in lineas[1:]:
        d = json.loads(linea)
        if d.get("file_path") == FILE_PATH:
            quitados += 1
            continue
        quedan.append(linea)

    nuevo = {
        "content": (
            resumen(estado)
            + "\n\nDel JSON de estado.json, cabecera y partes:\n"
            + cabecera_json
        ),
        "file_path": FILE_PATH,
        "file_type": "json",
        "start_line": 1,
        "end_line": n_lineas,
        "metadata_json": json.dumps(
            {"heading": FILE_PATH, "breadcrumb": "Estado del libro > estado.json"},
            ensure_ascii=False,
        ),
    }
    quedan.append(json.dumps(nuevo, ensure_ascii=False))

    cabecera["chunk_count"] = len(quedan) - 1
    quedan[0] = json.dumps(cabecera, ensure_ascii=False)

    KB.write_text("\n".join(quedan) + "\n", encoding="utf-8")
    print(
        f"{KB}: {previos} -> {cabecera['chunk_count']} fragmentos "
        f"(sustituidos {quitados} de {FILE_PATH}, líneas 1-{n_lineas})"
    )
    print(f"cifras: {estado.get('escritos')}/{estado.get('capitulos')} capítulos, "
          f"{estado.get('palabras')} palabras")

if __name__ == "__main__":
    main()
