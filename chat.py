#!/usr/bin/env python3
"""
Prototipo local: chatbot sobre el export de la KB pi-knowledge de «Los archivos».

Sin dependencias: solo la biblioteca estándar de Python 3.9+.
No escribe nada en disco. No toca el repositorio de la obra.
Para borrarlo todo:  rm -rf ~/chat-los-archivos
"""
import hashlib
import json
import os
import re
import sys
import time
import unicodedata
import urllib.request
import urllib.error
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# ---------------------------------------------------------------- configuración
AQUI = Path(__file__).resolve().parent
# En Render el puerto llega por $PORT; en local se usa 8731.
PUERTO = int(os.environ.get("PORT") or os.environ.get("CHAT_PUERTO") or "8731")
# 0.0.0.0 por defecto: en Render es obligatorio, y en la red local es lo que permite
# alcanzarlo desde otro equipo. Para cerrarlo a esta máquina: CHAT_HOST=127.0.0.1
HOST = os.environ.get("CHAT_HOST", "0.0.0.0")
# Se puede apuntar a un .jsonl suelto o a una copia dentro del repo (kb.jsonl).
def _ruta_kb() -> Path:
    for candidato in (os.environ.get("CHAT_KB"), AQUI / "kb.jsonl",
                      str(Path.home() / "los-archivos-kb-2026-12-12.jsonl")):
        if candidato:
            p = Path(candidato).expanduser()
            if p.exists():
                return p
    return Path(os.environ.get("CHAT_KB") or "kb.jsonl")


KB = _ruta_kb()
# Lista de modelos separada por comas, en orden de intento. El primero es el que se usa
# normalmente; los siguientes son reserva para cuando el primero falla (429 del proveedor,
# respuesta vacía, tiempo agotado). Así el servicio puede ir con un modelo gratuito y
# caer a uno de pago solo en el caso raro.
MODELOS = [m.strip() for m in os.environ.get(
    "CHAT_MODELO",
    "meta/muse-ember-1.1:free,deepseek/deepseek-v4.1-flash-1017",
).split(",") if m.strip()]
MODELO = MODELOS[0]  # el preferido, para /api/salud y los mensajes
# Fragmentos por consulta. 8 dejaba fuera pasajes que sí importan (recuentos, datos sueltos);
# 12 los recupera en preguntas conceptuales, aunque para cifras exactas el problema no es el
# número de fragmentos sino que el corpus no trae `estado.json` (ver README).
TOP_K = int(os.environ.get("CHAT_TOP", "12"))
MAX_POR_FICHERO = int(os.environ.get("CHAT_MAX_POR_FICHERO", "3"))
# Los modelos de razonamiento gastan miles de tokens pensando antes de escribir: con un
# techo bajo devuelven `content` vacío. 8000 deja sitio al razonamiento y a la respuesta.
MAX_TOKENS = int(os.environ.get("CHAT_MAX_TOKENS", "8000"))
MAX_PREGUNTA = int(os.environ.get("CHAT_MAX_PREGUNTA", "800"))
URL_API = "https://openrouter.ai/api/v1/chat/completions"
AUTH_PI = Path.home() / ".pi" / "agent" / "auth.json"

# Servicio público con una clave que paga el autor: topes de gasto. En memoria, así que
# se reinician al desplegar; sirven contra el abuso casual, no contra un ataque decidido.
LIMITE_POR_IP_HORA = int(os.environ.get("CHAT_LIMITE_POR_IP_HORA", "15"))
TOPE_DIARIO = int(os.environ.get("CHAT_TOPE_DIARIO", "200"))

# §0 guarda, bajo «Punto de reanudación», subsecciones de repasos antiguos (0 bis, 0 ter,
# 0 quater, 0 quinquies…) junto a los dossiers de capítulo, que son material vigente.
# Las primeras compiten con el estado actual y no llevan ninguna marca fiable de fecha,
# así que se penalizan; los dossiers y el índice de dossiers no.
PENALIZA_ARCHIVADO = os.environ.get("CHAT_PENALIZA_ARCHIVADO", "1") != "0"
FACTOR_ARCHIVADO = float(os.environ.get("CHAT_FACTOR_ARCHIVADO", "0.45"))
RE_SECCION_0 = re.compile(r"Punto de reanudaci\u00f3n\s*>\s*0\s+\S")
VIGENTE_0 = ("dossier de material", "\u00cdndice de los dossiers")


def es_archivo_s0(breadcrumb: str) -> bool:
    if not breadcrumb or not RE_SECCION_0.search(breadcrumb):
        return False
    return not any(v in breadcrumb for v in VIGENTE_0)


def clave_api() -> str:
    """Clave de OpenRouter: variable de entorno, o la que ya usa pi. Nunca se imprime."""
    k = os.environ.get("CHAT_API_KEY", "").strip()
    if k:
        return k
    try:
        return (json.loads(AUTH_PI.read_text()) or {}).get("openrouter", {}).get("key", "")
    except Exception:
        return ""


def ip_cliente(cabeceras, direccion) -> str:
    """Detrás del proxy de Render la IP real viene en X-Forwarded-For (primera entrada).
    Es falsificable, así que el tope diario global es la protección de verdad."""
    reenviada = cabeceras.get("X-Forwarded-For") or ""
    if reenviada:
        return reenviada.split(",")[0].strip()
    return (direccion or "?")[0]


class TopeGasto:
    """Ventana deslizante por IP + contador diario global. Sin persistencia a propósito."""

    def __init__(self, por_ip_hora: int, diario: int):
        self.por_ip_hora = por_ip_hora
        self.diario = diario
        self.por_ip = {}
        self.total = 0
        self.dia = time.strftime("%Y-%m-%d")
        self.lock = __import__("threading").Lock()

    def comprueba(self, ip: str):
        """Devuelve (permitido, motivo, espera_segundos)."""
        ahora = time.time()
        with self.lock:
            hoy = time.strftime("%Y-%m-%d")
            if hoy != self.dia:                      # cambio de día: contadores a cero
                self.dia, self.total = hoy, 0
            if self.total >= self.diario:
                return False, f"Tope diario de {self.diario} consultas alcanzado. Vuelve mañana.", 3600
            previas = [t for t in self.por_ip.get(ip, []) if ahora - t < 3600]
            if len(previas) >= self.por_ip_hora:
                espera = int(3600 - (ahora - previas[0]))
                return False, f"Has hecho {self.por_ip_hora} consultas en una hora. Espera {espera} s.", espera
            previas.append(ahora)
            self.por_ip[ip] = previas
            self.total += 1
            return True, "", 0

    def estado(self):
        with self.lock:
            return {"dia": self.dia, "usadas_hoy": self.total, "tope_diario": self.diario,
                    "por_ip_hora": self.por_ip_hora, "ips": len(self.por_ip)}


# ---------------------------------------------------------------------- tokens
STOP = set("""
a al algo algun alguna algunas alguno algunos ante antes aquel aquella aquellas aquello aquellos
asi aun bajo bien cada casi como con contra cual cuales cualquier cuando de del desde donde dos
el ella ellas ello ellos en entre era eran eres es esa esas ese eso esos esta estaba estado estan
estar estas este esto estos estoy fue fueron ha habia han has hasta hay la las le les lo los mas
me mi mientras mis mucho muchos muy nada ni no nos nosotros o os otra otras otro otros para pero
poco por porque que quien quienes se sea sean segun ser si sido sin sobre sois somos son soy su sus
tal tambien te tiene tienen todo todos tu tus un una unas uno unos vosotros y ya yo
""".split())

RE_TOKEN = re.compile(r"[a-z0-9\u00e1\u00e9\u00ed\u00f3\u00fa\u00fc\u00f1]+(?:[-/][a-z0-9\u00e1\u00e9\u00ed\u00f3\u00fa\u00fc\u00f1]+)*")


def normaliza(texto: str) -> str:
    texto = unicodedata.normalize("NFD", texto.lower())
    return "".join(c for c in texto if unicodedata.category(c) != "Mn")


def tokeniza(texto: str):
    toks = []
    for t in RE_TOKEN.findall(normaliza(texto)):
        toks.append(t)
        if "-" in t or "/" in t:                      # E-S-13 -> e, s, 13
            toks.extend(p for p in re.split(r"[-/]", t) if p)
    return [t for t in toks if t not in STOP and len(t) > 1 or t.isdigit()]


# ------------------------------------------------------------------------- KB
class Indice:
    def __init__(self, ruta: Path):
        self.ruta = ruta
        self.chunks, self.docs, self.df = [], [], {}
        self.mtime = 0.0
        self.fijado = None  # índice del fragmento de estado.json, si está en el corpus
        self.carga()

    def carga(self):
        if not self.ruta.exists():
            raise SystemExit(f"No existe el export: {self.ruta}\nGenera uno con knowledge_export.")
        self.mtime = self.ruta.stat().st_mtime
        self.chunks, self.docs, self.df = [], [], {}
        self.factores, self.n_archivados = [], 0
        with self.ruta.open(encoding="utf-8") as fh:
            for linea in fh:
                linea = linea.strip()
                if not linea:
                    continue
                try:
                    d = json.loads(linea)
                except json.JSONDecodeError:
                    continue
                if "content" not in d:                 # cabecera del export
                    continue
                meta = {}
                try:
                    meta = json.loads(d.get("metadata_json") or "{}")
                except json.JSONDecodeError:
                    pass
                d["_meta"] = meta
                self.chunks.append(d)
                archivado = PENALIZA_ARCHIVADO and es_archivo_s0(meta.get("breadcrumb") or "")
                self.n_archivados += 1 if archivado else 0
                self.factores.append(FACTOR_ARCHIVADO if archivado else 1.0)
                # el breadcrumb entra en el documento: refuerza aciertos por título
                toks = tokeniza(d["content"] + "\n" + (meta.get("breadcrumb") or "") + "\n" + d.get("file_path", ""))
                self.docs.append(toks)
                for t in set(toks):
                    self.df[t] = self.df.get(t, 0) + 1
        self.avgdl = (sum(len(d) for d in self.docs) / len(self.docs)) if self.docs else 0.0
        self.n = len(self.docs)
        # El estado canónico se fija: va siempre en el prompt. Son ~1 KB y es la única
        # fuente de las cifras (capítulos escritos, palabras), que BM25 sólo acierta si la
        # pregunta trae exactamente las palabras del fichero. Un dato de estado no debería
        # depender de cómo se pregunte.
        self.fijado = next(
            (i for i, c in enumerate(self.chunks) if c.get("file_path") == "estado.json"), None
        )
        try:
            self.huella = hashlib.sha256(self.ruta.read_bytes()).hexdigest()[:12]
        except OSError:
            self.huella = "?"

    def quizas_recarga(self):
        try:
            if self.ruta.stat().st_mtime != self.mtime:
                print(f"[kb] el export cambió; recargando {self.ruta}")
                self.carga()
        except OSError:
            pass

    def busca(self, consulta: str, top_k: int = TOP_K):
        import math
        self.quizas_recarga()
        q = tokeniza(consulta)
        if not q or not self.n:
            return []
        k1, b = 1.5, 0.75
        idf = {t: math.log(1 + (self.n - self.df.get(t, 0) + 0.5) / (self.df.get(t, 0) + 0.5)) for t in set(q)}
        puntos = []
        for i, toks in enumerate(self.docs):
            if not toks:
                continue
            tf = {}
            for t in toks:
                if t in idf:
                    tf[t] = tf.get(t, 0) + 1
            if not tf:
                continue
            dl = len(toks)
            s = 0.0
            for t, f in tf.items():
                s += idf[t] * (f * (k1 + 1)) / (f + k1 * (1 - b + b * dl / self.avgdl))
            s *= self.factores[i]
            if s > 0:
                puntos.append((s, i))
        puntos.sort(reverse=True)

        # diversidad: como mucho MAX_POR_FICHERO por documento
        elegidos, cuenta, scores = [], {}, {}
        for s, i in puntos:
            f = self.chunks[i].get("file_path", "?")
            if cuenta.get(f, 0) >= MAX_POR_FICHERO:
                continue
            cuenta[f] = cuenta.get(f, 0) + 1
            elegidos.append(i)
            scores[i] = s
            if len(elegidos) >= top_k:
                break
        if self.fijado is not None and self.fijado not in elegidos:
            elegidos.insert(0, self.fijado)
            scores.setdefault(self.fijado, 0.0)
        return [dict(self.chunks[i], _score=round(scores[i], 3)) for i in elegidos]


# ---------------------------------------------------------------------- prompt
SISTEMA = """Eres el asistente de consulta del proyecto «Los archivos», un libro de \
no ficción literaria que se escribe en /home/pasadesa/los-archivos.

Reglas:
- Responde SOLO con lo que digan los fragmentos aportados. Si no está en ellos, di con claridad \
«No consta en los fragmentos recuperados» y, si ayuda, indica qué fichero habría que consultar.
- No inventes hechos, capítulos, decisiones, fechas, nombres de personas ni citas.
- Cita siempre al final de cada afirmación relevante con la forma [fichero:línea-línea].
- Distingue lo aprobado de lo pendiente de revisión; el estado canónico está en APUNTES.md §0.
- Escribe en castellano de España, en prosa llana, sin adornos.
- Si la pregunta pide tu opinión sobre la obra, dilo así y sepáralo de lo que consta."""


def construye_prompt(consulta: str, frags) -> str:
    partes = ["Fragmentos del corpus del proyecto, con su ubicación:\n"]
    for n, f in enumerate(frags, 1):
        bc = f["_meta"].get("breadcrumb") or ""
        partes.append(
            f"--- [{n}] {f.get('file_path','?')}:{f.get('start_line','?')}-{f.get('end_line','?')}"
            + (f"  ({bc})" if bc else "")
            + f"\n{f['content']}\n"
        )
    partes.append(f"\nPregunta: {consulta}")
    return "\n".join(partes)


def _llama(modelo: str, consulta: str, frags):
    """Una llamada a un modelo concreto. Devuelve (texto, error). Si texto es None, error
    dice por qué; quien llama decide si prueba con el siguiente de la lista."""
    cuerpo = {
        "model": modelo,
        "messages": [
            {"role": "system", "content": SISTEMA},
            {"role": "user", "content": construye_prompt(consulta, frags)},
        ],
        "temperature": 0.2,
        "max_tokens": MAX_TOKENS,
    }
    req = urllib.request.Request(
        URL_API,
        data=json.dumps(cuerpo).encode(),
        headers={
            "Authorization": f"Bearer {clave_api()}",
            "Content-Type": "application/json",
            "HTTP-Referer": "http://localhost",
            "X-Title": "chat-los-archivos",
        },
    )
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            d = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        detalle = e.read().decode(errors="replace")[:200]
        return None, f"HTTP {e.code}: {detalle}"
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"
    # `content` puede llegar null: cuando el razonamiento del modelo consume todo el
    # presupuesto de tokens, el proveedor devuelve el mensaje vacío con finish_reason.
    try:
        eleccion = d["choices"][0]
        mensaje = eleccion.get("message") or {}
        txt = (mensaje.get("content") or "").strip()
        fin = eleccion.get("finish_reason") or "?"
        usados = (d.get("usage") or {}).get("completion_tokens", "?")
    except (KeyError, IndexError, AttributeError):
        return None, f"respuesta inesperada: {json.dumps(d)[:200]}"
    if not txt:
        return None, f"respuesta vacía (finish_reason={fin}, tokens={usados})"
    return txt, f"{time.time() - t0:.1f}s · {usados} tokens · {modelo}"


def consulta_modelo(consulta: str, frags):
    """Recorre MODELOS en orden. Devuelve (texto, meta) del primero que conteste; si
    fallan todos, (None, motivo) con lo que dijo cada uno."""
    if not clave_api():
        return None, "No hay clave de API. El prototipo funciona en modo recuperación: mira los fragmentos."
    fallos = []
    for n, modelo in enumerate(MODELOS):
        texto, info = _llama(modelo, consulta, frags)
        if texto is not None:
            if fallos:
                # quedó claro que el primero no servía: se dice, no se esconde
                return texto, f"{info} · reserva {n + 1}/{len(MODELOS)}"
            return texto, info
        fallos.append(f"{modelo}: {info}")
        if n + 1 < len(MODELOS):
            print(f"[modelo] {modelo} falló ({info}); se prueba el siguiente", flush=True)
    return None, "Ningún modelo contestó. " + " | ".join(fallos)


# ---------------------------------------------------------------------- servidor
def fuente(f):
    return {
        "fichero": f.get("file_path", "?"),
        "lineas": f"{f.get('start_line','?')}-{f.get('end_line','?')}",
        "breadcrumb": f["_meta"].get("breadcrumb") or "",
        "score": f.get("_score", 0),
        "extracto": f["content"][:400],
    }


# ------------------------------------------------------------------ A2A (1.0)
# La tarjeta se sirve en /.well-known/agent-card.json y el protocolo habla JSON-RPC 2.0
# en POST / (y /a2a). Reutiliza el mismo índice y los mismos modelos que el chat web.
# Los topes son aparte y más bajos: aquí pregunta cualquiera que descubra la tarjeta, no
# alguien que ha abierto la página.
URL_PUBLICA = (
    os.environ.get("CHAT_URL_PUBLICO")
    or os.environ.get("RENDER_EXTERNAL_URL")
    or f"http://127.0.0.1:{PUERTO}"
).rstrip("/")
A2A_POR_IP_HORA = int(os.environ.get("CHAT_A2A_POR_IP_HORA", "5"))
A2A_TOPE_DIARIO = int(os.environ.get("CHAT_A2A_TOPE_DIARIO", "80"))

# A2A 1.0: `supportedInterfaces` con `protocolVersion` en la interfaz, `securityRequirements`
# en vez de `security`, y sin `preferredTransport` ni `stateTransitionHistory`.
TARJETA = {
    "name": "Los Archivos",
    "description": (
        "Agente de consulta sobre «Los Archivos», obra literaria de no ficción en castellano: "
        "capítulos escritos, glosario, cronología, personas, fuentes y decisiones de composición. "
        "Solo lectura, sobre el corpus indexado del proyecto."
    ),
    "supportedInterfaces": [
        {"url": URL_PUBLICA, "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}
    ],
    "provider": {"organization": "Chamacoi", "url": "https://github.com/Chamacoi/Los-Archivos"},
    "version": "0.1.0",
    "documentationUrl": "https://github.com/Chamacoi/Los-Archivos",
    "capabilities": {"streaming": False, "pushNotifications": False},
    "defaultInputModes": ["text/plain"],
    "defaultOutputModes": ["text/plain"],
    "skills": [
        {
            "id": "consultar-obra",
            "name": "Consultar la obra",
            "description": (
                "Responde qué dice el manuscrito sobre un capítulo, personaje, concepto, fecha o "
                "decisión de composición, citando el capítulo o el fichero de donde sale el dato."
            ),
            "tags": ["literatura", "manuscrito", "glosario", "cronologia", "consultas"],
            "examples": [
                "¿De qué trata el capítulo I.27?",
                "¿Quién es El Servidor y de dónde viene el nombre Token Insight?",
                "¿Cuántos capítulos están escritos y cuántas palabras suman?",
                "Explícame la decisión 148.",
            ],
            "inputModes": ["text/plain"],
            "outputModes": ["text/plain"],
        }
    ],
}

SIN_FRAGMENTOS = (
    "No consta en los fragmentos recuperados: la pregunta no casa con ningún pasaje de la base."
)


def texto_de_partes(message):
    """Texto de un Message A2A. En 1.0 la parte es un miembro desnudo (`{"text": ...}`): el
    nombre del miembro es el discriminador. Se acepta también `kind`/`type` del solape 0.3."""
    partes = message.get("parts") if isinstance(message, dict) else None
    trozos = []
    for parte in partes or []:
        if isinstance(parte, str):
            trozos.append(parte)
            continue
        if not isinstance(parte, dict):
            continue
        if isinstance(parte.get("text"), str):
            trozos.append(parte["text"])
            continue
        if (parte.get("kind") or parte.get("type")) == "text":
            trozos.append(parte.get("text") or "")
    return "\n".join(t for t in trozos if t.strip()).strip()


class Manejador(BaseHTTPRequestHandler):
    indice: Indice = None  # type: ignore
    tope: "TopeGasto" = None  # type: ignore
    tope_a2a: "TopeGasto" = None  # type: ignore

    def log_message(self, fmt, *args):
        sys.stderr.write("[http] " + fmt % args + "\n")

    def _envia(self, codigo, cuerpo, tipo="application/json; charset=utf-8"):
        datos = cuerpo if isinstance(cuerpo, bytes) else json.dumps(cuerpo, ensure_ascii=False).encode()
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(datos)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(datos)

    def do_GET(self):
        try:
            self._get()
        except Exception as e:
            self.log_message("excepción en GET %s: %r", self.path, e)
            try:
                self._envia(500, {"error": f"fallo interno: {type(e).__name__}"})
            except Exception:
                pass

    def do_POST(self):
        try:
            self._post()
        except Exception as e:
            self.log_message("excepción en POST %s: %r", self.path, e)
            try:
                self._envia(500, {"error": f"fallo interno: {type(e).__name__}: {e}"})
            except Exception:
                pass

    def _get(self):
        if self.path in ("/", "/index.html"):
            html = (AQUI / "ui.html").read_bytes()
            return self._envia(200, html, "text/html; charset=utf-8")
        if self.path in ("/.well-known/agent-card.json", "/.well-known/agent.json",
                         "/agent-card.json"):
            return self._envia(200, TARJETA)
        if self.path == "/api/salud":
            ix = self.indice
            return self._envia(200, {
                "kb": str(ix.ruta), "chunks": ix.n, "vocabulario": len(ix.df),
                "modelo": MODELO, "modelos": MODELOS, "clave": bool(clave_api()), "tope": self.tope.estado(),
                "corpus": ix.huella,
                "a2a": {"tarjeta": f"{URL_PUBLICA}/.well-known/agent-card.json",
                        "protocolo": "1.0", "tope": self.tope_a2a.estado()},
            })
        if self.path in ("/healthz", "/health"):
            # ruta barata para el health check de Render: no toca el modelo ni la KB
            return self._envia(200, {"ok": True, "chunks": self.indice.n,
                                     "corpus": self.indice.huella})
        return self._envia(404, {"error": "no existe"})

    def _post(self):
        largo = int(self.headers.get("Content-Length") or 0)
        try:
            datos = json.loads(self.rfile.read(largo) or b"{}")
        except json.JSONDecodeError:
            return self._envia(400, {"error": "JSON inválido"})
        # A2A: JSON-RPC 2.0 en POST / y /a2a, antes de la validación de «pregunta», que no aplica.
        if self.path in ("/", "/a2a"):
            return self._rpc(datos)
        if not isinstance(datos, dict):
            return self._envia(400, {"error": "se esperaba un objeto JSON"})
        consulta = (datos.get("pregunta") or "").strip()
        if not consulta:
            return self._envia(400, {"error": "falta la pregunta"})
        if len(consulta) > MAX_PREGUNTA:
            return self._envia(413, {"error": f"La pregunta es demasiado larga (máximo {MAX_PREGUNTA} caracteres)."})

        if self.path == "/api/buscar":
            frags = self.indice.busca(consulta)
            return self._envia(200, {"fuentes": [fuente(f) for f in frags]})

        if self.path == "/api/chat":
            frags = self.indice.busca(consulta)
            if datos.get("solo_recuperar") or not clave_api():
                return self._envia(200, {
                    "respuesta": None,
                    "aviso": "Modo recuperación: sin modelo. Abajo están los fragmentos con mejor puntuación.",
                    "fuentes": [fuente(f) for f in frags],
                })
            if not frags:
                return self._envia(200, {
                    "respuesta": "No consta en los fragmentos recuperados: la pregunta no casa con ningún pasaje de la base.",
                    "fuentes": [],
                })
            # El tope se comprueba solo cuando de verdad se va a gastar dinero.
            permitido, motivo, espera = self.tope.comprueba(ip_cliente(self.headers, self.client_address))
            if not permitido:
                return self._envia(429, {"error": motivo, "reintentar_en": espera})
            texto, meta = consulta_modelo(consulta, frags)
            if texto is None:
                return self._envia(502, {"error": meta, "fuentes": [fuente(f) for f in frags]})
            return self._envia(200, {"respuesta": texto, "meta": meta, "fuentes": [fuente(f) for f in frags]})

        return self._envia(404, {"error": "no existe"})

    # ------------------------------------------------------------ JSON-RPC (A2A)
    def _rpc_error(self, ident, codigo, mensaje, extra=None):
        error = {"code": codigo, "message": mensaje}
        if extra:
            error["data"] = extra
        return self._envia(200, {"jsonrpc": "2.0", "id": ident, "error": error})

    def _rpc(self, datos):
        if (not isinstance(datos, dict) or datos.get("jsonrpc") != "2.0"
                or not isinstance(datos.get("method"), str)):
            return self._rpc_error(None, -32600, "invalid JSON-RPC 2.0 request")
        metodo, ident = datos["method"], datos.get("id")
        params = datos.get("params") or {}
        self.log_message("a2a %s", metodo)

        # A2A 1.0
        if metodo == "SendMessage":
            return self._a2a_send(params, ident, legacy=False)
        if metodo in ("GetTask", "ListTasks", "CancelTask"):
            return self._rpc_error(ident, -32601, "this agent is stateless: no tasks are stored")
        if metodo in ("SendStreamingMessage", "SubscribeToTask"):
            return self._rpc_error(ident, -32601, "streaming is not supported (capabilities.streaming=false)")
        # A2A 0.3, durante el solape (apéndice A.2 de la especificación)
        if metodo == "message/send":
            return self._a2a_send(params, ident, legacy=True)
        if metodo == "tasks/get":
            return self._rpc_error(ident, -32601, "this agent is stateless: no tasks are stored")
        if metodo == "message/stream":
            return self._rpc_error(ident, -32601, "streaming is not supported (capabilities.streaming=false)")
        return self._rpc_error(ident, -32601, f"method not supported: {metodo}")

    def _a2a_send(self, params, ident, legacy=False):
        message = params.get("message") if isinstance(params, dict) else None
        if not isinstance(message, dict):
            return self._rpc_error(ident, -32602, "params.message is required")
        consulta = texto_de_partes(message)
        if not consulta:
            return self._rpc_error(ident, -32602, "message.parts contains no text part")
        if len(consulta) > MAX_PREGUNTA:
            return self._rpc_error(ident, -32602,
                                   f"message too long ({len(consulta)} > {MAX_PREGUNTA} chars)")
        context_id = message.get("contextId") or str(uuid.uuid4())

        frags = self.indice.busca(consulta)
        fuentes = [fuente(f) for f in frags]
        if not frags:
            texto, meta = SIN_FRAGMENTOS, "sin fragmentos"
        elif not clave_api():
            # Sin modelo configurado el agente no inventa: devuelve el material recuperado.
            lista = "; ".join(f"{f['fichero']}:{f['lineas']}" for f in fuentes[:5])
            texto = ("Modo recuperación: no hay modelo configurado. "
                     f"Los pasajes con mejor puntuación son {lista}.")
            meta = "sin modelo"
        else:
            # El tope solo se comprueba cuando de verdad se va a gastar dinero.
            permitido, motivo, espera = self.tope_a2a.comprueba(
                ip_cliente(self.headers, self.client_address))
            if not permitido:
                return self._rpc_error(ident, -32000, motivo, {"retry_after_s": espera})
            texto, meta = consulta_modelo(consulta, frags)
            if texto is None:
                return self._rpc_error(ident, -32603, "the agent could not complete the request",
                                       {"reason": str(meta)[:300]})

        mensaje = {
            "messageId": str(uuid.uuid4()),
            "contextId": context_id,
            "role": "ROLE_AGENT",
            "parts": [{"text": texto}],
            "metadata": {
                "modelo": str(meta),
                "fuentes": [{"fichero": f["fichero"], "lineas": f["lineas"]} for f in fuentes],
            },
        }
        # 1.0 responde `{ message }`; un cliente 0.3 que siga llamando `message/send` recibe
        # la forma 0.3 que conoce: `kind` y rol en minúscula.
        resultado = (
            {**mensaje, "role": "agent", "kind": "message",
             "parts": [{"kind": "text", "text": texto}]}
            if legacy else {"message": mensaje}
        )
        return self._envia(200, {"jsonrpc": "2.0", "id": ident, "result": resultado})


def main():
    ix = Indice(KB)
    print(f"[kb] {ix.n} fragmentos de {ix.ruta}  ({ix.ruta.stat().st_size/1024:.0f} KB, {len(ix.df)} términos)", flush=True)
    print(f"[kb] modelos: {' -> '.join(MODELOS)}   clave: {'sí' if clave_api() else 'NO (modo recuperación)'}", flush=True)
    print(f"[kb] penalización de §0 archivado: {'sí' if PENALIZA_ARCHIVADO else 'no'} "
          f"(factor {FACTOR_ARCHIVADO}, {ix.n_archivados} fragmentos afectados)", flush=True)
    Manejador.indice = ix
    Manejador.tope = TopeGasto(LIMITE_POR_IP_HORA, TOPE_DIARIO)
    Manejador.tope_a2a = TopeGasto(A2A_POR_IP_HORA, A2A_TOPE_DIARIO)
    print(f"[kb] huella del corpus: {ix.huella}", flush=True)
    print(f"[kb] topes: {LIMITE_POR_IP_HORA}/hora por IP, {TOPE_DIARIO}/día en total", flush=True)
    print(f"[a2a] tarjeta: {URL_PUBLICA}/.well-known/agent-card.json"
          f"   topes: {A2A_POR_IP_HORA}/hora por IP, {A2A_TOPE_DIARIO}/día en total", flush=True)
    srv = ThreadingHTTPServer((HOST, PUERTO), Manejador)
    print(f"[web] http://{'127.0.0.1' if HOST in ('0.0.0.0', '::') else HOST}:{PUERTO}/   (Ctrl+C para parar)", flush=True)
    if HOST in ("0.0.0.0", "::"):
        import socket as _s
        try:
            sondeo = _s.socket(_s.AF_INET, _s.SOCK_DGRAM)
            sondeo.connect(("192.168.1.1", 9))
            ip = sondeo.getsockname()[0]
            sondeo.close()
            print(f"[web] desde otro equipo de la red: http://{ip}:{PUERTO}/", flush=True)
        except OSError:
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[web] parado")


if __name__ == "__main__":
    main()
