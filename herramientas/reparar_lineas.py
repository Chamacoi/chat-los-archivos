#!/usr/bin/env python3
"""
Realinea las líneas de un export de pi-knowledge contra los ficheros reales del repo.

Por qué existe: `knowledge_update` reutiliza los fragmentos que no han cambiado y conserva
sus números de línea antiguos. Si el fichero crece por arriba (y APUNTES.md crece por arriba
en cada sesión), los fragmentos de más abajo quedan etiquetados con líneas que ya no
corresponden. El texto sigue siendo bueno; la referencia, no. Y una cita mal referenciada es
peor que ninguna, porque no se puede comprobar.

Método exacto: se normaliza el fichero entero (espacios colapsados) guardando de qué línea
viene cada carácter, se busca en él el contenido completo del fragmento y se traduce la
posición encontrada a línea inicial y final. Si el fragmento aparece varias veces se elige la
ocurrencia más cercana a la línea antigua. Si no aparece, se deja como estaba y se cuenta.

Uso:
    python3 reparar_lineas.py kb.jsonl ~/los-archivos [salida.jsonl]
"""
import json
import sys
from collections import defaultdict
from pathlib import Path


def norm(t: str) -> str:
    return " ".join(t.split())


class Fichero:
    """Texto normalizado del fichero + de qué línea viene cada carácter."""

    def __init__(self, ruta: Path):
        self.lineas = ruta.read_text(encoding="utf-8").split("\n")
        trozos, mapa = [], []
        for i, linea in enumerate(self.lineas):
            n = norm(linea)
            if not n:
                continue
            trozos.append(n)
            mapa.extend([i] * (len(n) + 1))     # +1 por el espacio separador
        self.texto = "".join(n + " " for n in trozos)
        self.mapa = mapa

    def busca(self, cuerpo: str, pista: int):
        """Devuelve (línea_inicio, línea_fin) o None."""
        if not cuerpo or not self.texto:
            return None
        posiciones, desde = [], 0
        while True:
            i = self.texto.find(cuerpo, desde)
            if i < 0:
                break
            posiciones.append(i)
            desde = i + 1
            if len(posiciones) > 40:
                break
        if not posiciones:
            return None
        # la ocurrencia más cercana a la línea antigua
        mejor = min(posiciones, key=lambda p: abs(self.mapa[p] + 1 - pista) if p < len(self.mapa) else 10**9)
        ini = self.mapa[mejor]
        fin = self.mapa[min(mejor + len(cuerpo) - 1, len(self.mapa) - 1)]
        return ini + 1, fin + 1


def main():
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    entrada, raiz = Path(sys.argv[1]), Path(sys.argv[2]).expanduser()
    salida = Path(sys.argv[3]) if len(sys.argv) > 3 else entrada.with_suffix(".reparado.jsonl")

    cabecera, chunks = None, []
    for linea in entrada.open(encoding="utf-8"):
        linea = linea.strip()
        if not linea:
            continue
        d = json.loads(linea)
        if "content" not in d and cabecera is None:
            cabecera = d
            continue
        chunks.append(d)

    por_fichero = defaultdict(list)
    for n, d in enumerate(chunks):
        por_fichero[d.get("file_path")].append(n)

    cambiados = fallos = 0
    informes = []
    for fichero, indices in por_fichero.items():
        ruta = raiz / fichero
        if not ruta.exists():
            informes.append(f"  {fichero}: no está en el repo, intacto ({len(indices)})")
            continue
        f = Fichero(ruta)
        aqui = 0
        for n in indices:
            d = chunks[n]
            cuerpo = norm(d["content"])
            hallado = f.busca(cuerpo, d.get("start_line") or 0)
            if hallado is None:
                fallos += 1
                continue
            if hallado != (d.get("start_line"), d.get("end_line")):
                d["start_line"], d["end_line"] = hallado
                cambiados += 1
                aqui += 1
        informes.append(f"  {fichero:<46} {len(indices):4d} fragmentos, {aqui:4d} realineados")

    with salida.open("w", encoding="utf-8") as fh:
        if cabecera:
            fh.write(json.dumps(cabecera, ensure_ascii=False) + "\n")
        for d in chunks:
            fh.write(json.dumps(d, ensure_ascii=False) + "\n")

    for l in informes:
        print(l)
    print(f"\nfragmentos: {len(chunks)}   realineados: {cambiados}   sin localizar: {fallos}")
    print(f"escrito en: {salida}")


if __name__ == "__main__":
    main()
