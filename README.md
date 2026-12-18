# chat-los-archivos

Chatbot que responde preguntas sobre el corpus del proyecto **«Los archivos»** (un libro de no
ficción literaria que se escribe en <https://github.com/Chamacoi/Los-Archivos>) consultando una base
de conocimiento extraída de sus propios apuntes, manuscrito y estudios.

Cada respuesta cita el fichero y las líneas de donde sale, para poder comprobarla en el repositorio
del libro.

## Cómo funciona

1. Carga en memoria `kb.jsonl` (1.334 fragmentos del corpus, ~1,7 MB) y construye un índice **BM25**.
2. Puntúa los fragmentos contra la pregunta y se queda con los 8 mejores, con un máximo de 3 por
   fichero.
3. Los mete en el prompt, con su ubicación, y llama a un modelo vía OpenRouter: primero el
   **gratuito** (`meta/muse-ember-1.1:free`) y, si ese falla (429 del proveedor, respuesta
   vacía, tiempo agotado), el de pago como reserva.
4. Devuelve la respuesta junto con los fragmentos usados.

El fragmento de **`estado.json`** va siempre en el prompt, el primero, aunque BM25 no lo puntúe:
son ~1 KB y es la única fuente de las cifras de avance. Un dato de estado no debería depender de
que la pregunta traiga exactamente las palabras del fichero.

Sin base de datos, sin vectores, sin dependencias: solo la biblioteca estándar de Python. El
servicio entero ocupa menos de 100 MB de RAM, así que cabe en el plan gratuito de Render.

Los fragmentos coinciden con el texto público del repositorio del libro. La sección `SINOPSIS/`,
que no se publica, queda fuera de la base de conocimiento.

## Ejecutar en local

```sh
python3 chat.py          # http://127.0.0.1:8731/
```

Necesita `CHAT_API_KEY` con una clave de OpenRouter (o un `~/.pi/agent/auth.json` si vienes de `pi`).
Sin clave funciona igual en modo recuperación: muestra los fragmentos y no llama a ningún modelo.

## Variables de entorno

| Variable | Por defecto | Para qué |
|---|---|---|
| `PORT` | `8731` | puerto (Render lo inyecta) |
| `CHAT_HOST` | `0.0.0.0` | interfaz de escucha |
| `CHAT_API_KEY` | — | clave de OpenRouter |
| `CHAT_MODELO` | `meta/muse-ember-1.1:free,deepseek/deepseek-v4.1-flash-1017` | modelos, en orden de intento (ver abajo) |
| `CHAT_TOP` | `8` | fragmentos por consulta |
| `CHAT_MAX_TOKENS` | `8000` | techo de la respuesta (los modelos que razonan gastan miles) |
| `CHAT_MAX_PREGUNTA` | `800` | longitud máxima de la pregunta |
| `CHAT_LIMITE_POR_IP_HORA` | `15` | tope por IP |
| `CHAT_TOPE_DIARIO` | `200` | tope global diario |
| `CHAT_KB` | `kb.jsonl` | ruta del corpus |
| `CHAT_PENALIZA_ARCHIVADO` | `1` | marca como archivo los repasos antiguos de §0 |
| `CHAT_FACTOR_ARCHIVADO` | `0.45` | cuánto se les penaliza |
| `CHAT_URL_PUBLICO` | `RENDER_EXTERNAL_URL`, o la IP local | origen público que declara la tarjeta A2A |
| `CHAT_A2A_POR_IP_HORA` | `5` | tope A2A por IP y hora (aparte del de la web) |
| `CHAT_A2A_TOPE_DIARIO` | `80` | tope A2A global diario |

## Elegir modelo y cadena de reserva

`CHAT_MODELO` admite una **lista separada por comas**: se intenta en orden y responde el
primero que conteste. Si el primero devuelve 429 (límite del proveedor), una respuesta vacía o
un tiempo agotado, se pasa al siguiente, y la respuesta lo dice en `meta` (`… · reserva 2/2`).
Si fallan todos, la página muestra el motivo de cada uno en vez de un error opaco.

La combinación desplegada es **gratis primero, de pago de reserva**:

| Modelo | Coste medido | Latencia |
|---|---|---|
| `meta/muse-ember-1.1:free` | 0 $ | 16–20 s |
| `deepseek/deepseek-v4.1-flash-1017` | 0,0006 $ | 4–7 s |

La cuenta de OpenRouter permite **1000 peticiones diarias a modelos `:free`**; el tope propio
del servicio (200/día) queda por debajo. Para no gastar nunca, pon un solo modelo:
`CHAT_MODELO=meta/muse-ember-1.1:free`.

Antes de cambiar de modelo o de proveedor, **pruébalo con el corpus real** sin tocar el servicio:

```sh
# qué modelos ve tu clave
python3 herramientas/probar_proveedor.py --listar --base https://api.openai.com/v1

# una pregunta real con el prompt y los fragmentos que usa el servicio
python3 herramientas/probar_proveedor.py --base https://api.openai.com/v1 \
  --modelo <id> --pregunta "¿Qué se decide con el cuadrante del año pasado?" --tokens 8000
```

La clave se lee de `CHAT_API_KEY` o de `~/.config/chat-los-archivos/clave` (línea única,
`chmod 600`), y solo se imprime su huella SHA-256.

**La API de OpenAI no tiene plan gratuito** (sin créditos responde
`credit_balance_exhausted`), y sus modelos no incluyen ningún `deepseek`: el "DeepSeek R1" de
la web de OpenAI no se puede llamar por API. Comprobado el 2026-12-12 con una clave real.

## Desplegar en Render

Incluye `render.yaml` (Blueprint): *New → Blueprint*, elige este repositorio y pega
`CHAT_API_KEY` cuando lo pida. Si prefieres hacerlo a mano: *New → Web Service*, runtime **Python
3**, build `pip install -r requirements.txt`, start `python chat.py`, health check `/healthz`.

## Endpoints

- `GET /` — la página.
- `GET /healthz` — health check barato (no toca la KB ni el modelo).
- `GET /api/salud` — fragmentos, modelos (lista), contadores de tope.
- `POST /api/chat` — `{"pregunta": "..."}` → respuesta + fuentes.
- `POST /api/buscar` — `{"pregunta": "..."}` → solo fragmentos, sin gastar modelo.
- `GET /.well-known/agent-card.json` — **Agent Card A2A 1.0** (también en `/agent.json`, ruta antigua).
- `POST /` y `POST /a2a` — **JSON-RPC 2.0 del protocolo A2A**.

## Agente A2A

El mismo índice y los mismos modelos, expuestos como agente A2A 1.0. La tarjeta declara
`supportedInterfaces[{url, protocolBinding: "JSONRPC", protocolVersion: "1.0"}]` y el método es
`SendMessage`, cuyo resultado es `{ message }` con `role: "ROLE_AGENT"` y partes `{ text }`; las
fuentes recuperadas viajan en `message.metadata.fuentes`.

```sh
curl -s https://chat-los-archivos.onrender.com/.well-known/agent-card.json

curl -s -X POST https://chat-los-archivos.onrender.com/ \
  -H 'content-type: application/json' \
  -d '{"jsonrpc":"2.0","id":"1","method":"SendMessage","params":{"message":{
        "role":"ROLE_USER","messageId":"m1",
        "parts":[{"text":"¿Quién es El Servidor?"}]}}}'
```

Notas:

- Los métodos 0.3 `message/send`, `tasks/get` y `message/stream` siguen aceptándose y se responden
  con las formas 0.3 (apéndice A.2 de la especificación). `GetTask`, `ListTasks`, `CancelTask`,
  `SendStreamingMessage` y `SubscribeToTask` contestan `-32601`: no hay estado ni streaming.
- **No hay autenticación**: cualquiera que descubra la tarjeta puede preguntar. Por eso los topes
  son aparte y más bajos (5/hora por IP, 80/día), y `A2A_TOPE_DIARIO` es la factura que te protege.
- En el plan gratuito de Render el servicio **duerme** sin tráfico: el primer `SendMessage` tras la
  siesta tarda en arrancar.

## Realinear las líneas del corpus

`pi-knowledge` reutiliza los fragmentos que no han cambiado y conserva sus números de línea
antiguos. Si el fichero crece por arriba —y `APUNTES.md` crece por arriba en cada sesión—, las
citas acaban apuntando a líneas que ya no corresponden. `herramientas/reparar_lineas.py`
localiza el contenido completo de cada fragmento en el fichero real y reescribe
`start_line`/`end_line`:

```sh
python3 herramientas/reparar_lineas.py kb.jsonl ~/los-archivos kb.jsonl.nuevo
```

Medido sobre los exports del 2026-12-12 y del 2026-12-17: de un 30 % de fragmentos correctamente situados a un
100 %. La huella del corpus desplegado se publica en `/healthz` (`corpus`), para saber qué
versión está sirviendo el servicio.

## Actualizar el corpus

`kb.jsonl` es un volcado de la base de conocimiento del proyecto. Se regenera con `pi-knowledge`
(`knowledge_update` + `knowledge_export`) y se sustituye el fichero; un `git push` basta para que
Render vuelva a desplegar.

**El orden importa, y es este.** Los fragmentos los genera la copia local de «Los archivos», no
GitHub, así que si se exporta antes de publicar el servicio sirve texto que todavía no es público y
rompe la promesa de que cada respuesta se puede comprobar en el repositorio del libro.

1. **Publicar la obra:** `cd ~/los-archivos && git push origin main` (comprobar
   `git rev-list --left-right --count origin/main...HEAD` → `0 0`).
2. **Actualizar la KB:** `knowledge_update` sobre `los-archivos` (incremental; el daemon de
   pi-knowledge tiene que estar vivo).
3. **Exportar:** `knowledge_export` → `~/los-archivos-kb-<aaaa-mm-dd>.jsonl`.
4. **Realinear las líneas:** `python3 herramientas/reparar_lineas.py <export> ~/los-archivos kb.jsonl`
   (sin esto, las citas `fichero:línea` apuntan a otro sitio; hay que hacerlo siempre).
4 bis. **Añadir el estado canónico:** `python3 herramientas/anadir_estado.py` (idempotente).
   La KB excluye `estado.json`, así que sin este paso el bot no puede decir cuántos capítulos hay
   escritos ni cuántas palabras suman: el dato no está en lo que indexa.
5. **Subir el chatbot:** `git commit` + `git push` de este repo → Render redespliega solo.
6. **Comprobar:** `curl -s https://chat-los-archivos.onrender.com/healthz` y contrastar `corpus` con
   `sha256sum kb.jsonl | cut -c1-12` y con el `raw.githubusercontent.com` del repo.

## Licencia

El código de este repositorio es libre de usar. El texto del libro pertenece a su autor.
