#!/usr/bin/env python3
"""
Prueba un proveedor de modelo (compatible con la API de chat de OpenAI) antes de
cambiar `chat.py`. No imprime nunca la clave: solo su huella.

    # 1. ver qué modelos ofrece la clave
    python3 herramientas/probar_proveedor.py --listar \
        --base https://api.openai.com/v1

    # 2. probar un modelo con una pregunta real, sobre el corpus real
    python3 herramientas/probar_proveedor.py \
        --base https://api.openai.com/v1 --modelo deepseek-r1 \
        --pregunta "¿Qué se decide con el cuadrante del año pasado?"

La clave se lee de `CHAT_API_KEY` o del fichero `~/.config/chat-los-archivos/clave`
(una sola línea; `chmod 600`). Así no hace falta pegarla en el historial de la consola.

La prueba de pregunta usa el mismo índice BM25, el mismo prompt y el mismo número de
fragmentos que el servicio, así que lo que veas aquí es lo que verá el usuario.
"""
import argparse
import hashlib
import importlib.util
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parent
FICHERO_CLAVE = Path.home() / ".config" / "chat-los-archivos" / "clave"


def carga_chat():
    spec = importlib.util.spec_from_file_location("chat", RAIZ / "chat.py")
    chat = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(chat)
    return chat


def clave() -> str:
    k = os.environ.get("CHAT_API_KEY", "").strip()
    if k:
        return k
    try:
        k = FICHERO_CLAVE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return k


def huella(k: str) -> str:
    return hashlib.sha256(k.encode()).hexdigest()[:12]


def pide(url: str, k: str, cuerpo=None, timeout=300):
    datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
    cabeceras = {"Authorization": f"Bearer {k}", "Content-Type": "application/json"}
    req = urllib.request.Request(url, data=datos, headers=cabeceras,
                                method="POST" if datos else "GET")
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode()), time.time() - t0
    except urllib.error.HTTPError as e:
        detalle = e.read().decode(errors="replace")[:500]
        raise SystemExit(f"HTTP {e.code} de {url}\n{detalle}")


def listar(base: str, k: str):
    d, dt = pide(base.rstrip("/") + "/models", k, timeout=60)
    modelos = d.get("data") or d.get("models") or []
    print(f"[clave] {huella(k)}  ·  {len(modelos)} modelos en {base}  ({dt:.1f}s)\n")
    for m in sorted(modelos, key=lambda x: str(x.get("id", ""))):
        extra = m.get("owned_by") or m.get("object") or ""
        print(f'  {str(m.get("id","")):55s} {extra}')


def probar(chat, base: str, k: str, modelo: str, pregunta: str, tokens: int):
    ix = chat.Indice(chat.KB)
    frags = ix.busca(pregunta)
    print(f"[kb] {ix.n} fragmentos en {ix.ruta.name}; recuperados {len(frags)}", flush=True)
    if not frags:
        raise SystemExit("La pregunta no casa con ningún fragmento: prueba otra.")
    cuerpo = {
        "model": modelo,
        "messages": [
            {"role": "system", "content": chat.SISTEMA},
            {"role": "user", "content": chat.construye_prompt(pregunta, frags)},
        ],
        "temperature": 0.2,
        "max_tokens": tokens,
    }
    d, dt = pide(base.rstrip("/") + "/chat/completions", k, cuerpo)
    ch = (d.get("choices") or [{}])[0]
    msg = ch.get("message") or {}
    texto = (msg.get("content") or "").strip()
    razona = (msg.get("reasoning_content") or msg.get("reasoning") or "")
    uso = d.get("usage") or {}
    print(f"--- {modelo}  {dt:.1f}s  finish={ch.get('finish_reason')}  "
          f"tokens={uso.get('completion_tokens','?')}  razonamiento={len(razona)} car.")
    if not texto:
        print("[!] respuesta vacía: el modelo se ha gastado el presupuesto razonando. "
              f"Sube --tokens (ahora {tokens}).")
        if razona:
            print("\n--- razonamiento (recortado)\n" + razona[:1200])
        return
    print("\n" + texto)
    citas = texto.count("[")
    print(f"\n[citas] {citas} corchetes · longitud {len(texto)} caracteres")


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--base", default="https://api.openai.com/v1",
                   help="URL base del proveedor, sin /chat/completions")
    p.add_argument("--modelo", help="id exacto del modelo")
    p.add_argument("--listar", action="store_true", help="solo listar modelos")
    p.add_argument("--pregunta", default="¿Qué se decide con el cuadrante del año pasado en I.29?")
    p.add_argument("--tokens", type=int, default=8000, help="techo de la respuesta")
    args = p.parse_args()

    k = clave()
    if not k:
        print("Falta la clave. Guárdala en ~/.config/chat-los-archivos/clave\n"
              "  mkdir -p ~/.config/chat-los-archivos && chmod 700 ~/.config/chat-los-archivos\n"
              "  printf '%s\\n' 'TU_CLAVE' > ~/.config/chat-los-archivos/clave\n"
              "  chmod 600 ~/.config/chat-los-archivos/clave\n"
              "(o exporta CHAT_API_KEY)", file=sys.stderr)
        return 1
    print(f"[clave] {huella(k)}  ·  origen: "
          f"{'CHAT_API_KEY' if os.environ.get('CHAT_API_KEY') else FICHERO_CLAVE}")

    if args.listar or not args.modelo:
        listar(args.base, k)
        return 0
    probar(carga_chat(), args.base, k, args.modelo, args.pregunta, args.tokens)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
