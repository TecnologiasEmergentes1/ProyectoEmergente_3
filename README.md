# Ciudad Limpia

Monitoreo del nivel de llenado de basureros (sensor ultrasónico + ESP32 → MQTT).
Un servidor Python valida y guarda las lecturas y envía alertas por Telegram.
Mientras no haya hardware, `wokwi/` simula los cinco basureros con un ESP32 en Wokwi
(ver [wokwi/README.md](wokwi/README.md)) y `simulador/` publica lecturas falsas desde Python.

## Integrantes (grupo 3)

- Tania Nayeli Oliva Murillo
- Wilmer Josué Sánchez Gómez
- Julio Cesar Guevara
- Daniel Eduardo Rodríguez Rápalo

Proyecto de la clase de Tecnologías Emergentes.

## Preparación (Windows / PowerShell)

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env   
```

Se necesita un broker MQTT en `MQTT_HOST:MQTT_PORT` (por ejemplo [Mosquitto](https://mosquitto.org/download/)).
Sin token de Telegram el servidor funciona igual y las alertas salen solo por consola.

## Arranque rápido (scripts)

Desde la raíz del repo, con `.venv` ya creado y el broker MQTT corriendo:

```powershell
.\iniciar.ps1          # servidor con la base normal
.\demo.ps1             # demo: borra demo.db y abre servidor y simulador (--demo)
.\demo.ps1 -Rapido     # igual, con llenado acelerado (--rapido)
```

**Para cerrar:** con `iniciar.ps1`, Ctrl+C en esa terminal. Con `demo.ps1` se abren dos
ventanas: Ctrl+C en cada una y luego `exit` (o cerrar la ventana). Antes de repetir la demo,
detené el servidor anterior; si no, `demo.db` sigue en uso y el script se detiene.

Si PowerShell bloquea los scripts, este comando los permite solo en la sesión actual:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

## Ejecutar (desde la raíz del repo, cada uno en su terminal)

```powershell
python -m backend.main                      # servidor
python -m simulador.simulador               # publica cada 5 s
python -m simulador.simulador --rapido --intervalo 2   # alertas en pocos minutos
python -m simulador.simulador --falla       # el basurero 1 envía lecturas inválidas
python -m simulador.simulador --silencio 2  # el basurero 2 deja de reportar
python -m simulador.simulador --auto-vaciar # los llenos se vacían solos
python -m simulador.simulador --bateria-baja 2 # el basurero 2 envía batería baja (por defecto el 1)
```

### Demo de la ruta

Con niveles fijos: rojos en #1 (norte), #3 (medio) y #2 (sur); #4 es un amarillo cercano que
entra de paso y #5 uno lejano que queda fuera. Conviene usar una base nueva, porque las
lecturas de la última hora cuentan para la velocidad de llenado:

```powershell
$env:DB_PATH="demo.db"; Remove-Item demo.db -ErrorAction SilentlyContinue
python -m backend.main                  # servidor
python -m simulador.simulador --demo    # en otra terminal; luego /ruta en Telegram
```

Un basurero simulado que llega a 100 % se queda lleno hasta recibir una orden de
recolección; entonces el camión tarda de 10 a 30 s (3 a 8 con `--rapido`).

## Simulación en Wokwi

La carpeta `wokwi/` tiene **5 proyectos** de ESP32 con HC-SR04, uno por basurero de
`backend/db.py` (`basurero1/` a `basurero5/`: `sketch.ino`, `diagram.json` y
`libraries.txt`). Los cinco sketches son iguales salvo `BASURERO_ID` y `ALTURA_CM`, y las
pruebas lo verifican. Pasos y circuito en [wokwi/README.md](wokwi/README.md).

- **Proyecto publicado:** <https://wokwi.com/projects/480266379399002113> corresponde al
  **basurero 1** (Parque Central) y es el que se incrusta en la sección Demo de la web.
- **Prefijo MQTT:** `ciudadlimpia`, el mismo del servidor y del simulador de Python
  (`ciudadlimpia/basurero/{id}/nivel`).
- **Broker:** el público `broker.hivemq.com` (puerto 1883). Para que el servidor reciba las
  lecturas de Wokwi, en `.env` pon `MQTT_HOST=broker.hivemq.com`.
- El LED azul indica una recolección pendiente, y el firmware también reacciona a las
  órdenes y cancelaciones que publica el servidor.

## Página web y realidad aumentada

La página comercial está en `web/` (HTML, CSS y JS sin dependencias) y se publica en GitHub
Pages con `.github/workflows/pages.yml` cada vez que cambia `web/` en `main`:

- Página: <https://tecnologiasemergentes1.github.io/ProyectoEmergente_3/>
- Realidad aumentada: <https://tecnologiasemergentes1.github.io/ProyectoEmergente_3/ar/>

La pestaña **Realidad aumentada** muestra el basurero en 3D con `<model-viewer>`; desde un
celular Android (ARCore) o un iPhone el botón «Verlo en su calle (RA)» lo coloca a tamaño
real. El modelo (`basurero.glb`, `basurero.usdz` y `poster.webp`) está en `web/ar/modelo/`.
Detalles en [web/README.md](web/README.md) y [web/ar/README.md](web/ar/README.md). Para que
los enlaces funcionen, Pages debe estar activado en el repositorio (Settings → Pages →
Source: GitHub Actions).

### Modelo 3D (`modelo3d/`)

`modelo3d/basurero.blend` es el archivo fuente de Blender y `modelo3d/basurero.py` el script
que lo genera y exporta el GLB, el USDZ y el póster a `web/ar/modelo/`. Está fuera de `web/`
a propósito, para que GitHub Pages no lo publique. Para regenerarlo, con Blender 4.2 o
superior:

```powershell
blender -b --factory-startup -P modelo3d/basurero.py
```

## Bot de Telegram

`TELEGRAM_CHAT_ID` admite uno o varios chats separados por coma (ej. `123456,-100987654`):
reciben las alertas. `TELEGRAM_CUADRILLA_CHAT_ID` (mismo formato) recibe las órdenes de
recolección; si está vacío, van a `TELEGRAM_CHAT_ID`. El bot solo atiende a los chats de
esas dos variables. Usa long polling (se activa solo si hay token y `TELEGRAM_CHAT_ID`).

### Flujo de recolección

1. En una alerta amarilla o roja, **🚛 Enviar a recolectar** crea una asignación pendiente,
   avisa a la cuadrilla y publica la orden por MQTT.
2. El vaciado se registra cuando el sensor detecta una caída de más de 40 puntos, y eso
   completa la asignación.
3. Con una asignación pendiente la alerta roja no se repite; a los 60 minutos, si sigue en
   amarillo o rojo, se envía un único recordatorio.
   Con una asignación pendiente, un nivel de 15 % o menos también cuenta como vaciado.
4. Solo si el sensor está en falla, la alerta trae **Confirmar vaciado manual**.

Comandos: `/estado`, `/criticos` (rojos, de mayor a menor), `/pendientes`, `/cancelar <id_basurero>`, `/ruta`,
`/pregunta <texto>`, `/ayuda`, `/start`.

`/ruta` propone qué basureros visitar y en qué orden, con botones **✅ Aprobar y enviar** y
**❌ Rechazar**. No se envía nada hasta aprobarla, y solo los chats de `TELEGRAM_CHAT_ID`
(supervisores) pueden aprobar o rechazar. El mensaje muestra las paradas numeradas con nivel
y tipo, la distancia total, los amarillos que quedan fuera y un enlace de Google Maps (que en
la web admite unos 10 puntos).

El código decide la selección y el orden (`backend/agente.py` y `backend/ruta.py`):

- **Rojos** (90 % o más): entran siempre.
- **Amarillos urgentes**: 80 % o más, o llegan al 100 % en menos de 12 horas al ritmo actual.
- **Amarillos de paso** (el resto): se agregan de menor a mayor desvío, mientras el kilómetro
  extra no supere `RUTA_DESVIO_MAX_KM`.
- Verdes y basureros con recolección pendiente: nunca. Los que tienen una lectura de más de
  30 minutos van al final.

El orden es el recorrido más corto desde la entrada hasta la salida, en línea recta
(haversine): exacto hasta 8 paradas; con más, vecino más cercano y 2-opt.

#### Coordenadas de la ruta (simuladas)

La ruta del camión es **simulada**. Se cambia editando estas líneas del `.env`:

| Variable | Contenido |
|---|---|
| `RUTA_ENTRADA_LAT`, `RUTA_ENTRADA_LON` | donde empieza el camión (150 m al norte del primer basurero) |
| `RUTA_SALIDA_LAT`, `RUTA_SALIDA_LON` | donde termina (150 m al sur del último); vacía = la entrada |
| `RUTA_DESVIO_MAX_KM` | desvío máximo para un amarillo de paso; vacía = 0.30 |

Sin entrada, `/ruta` usa el orden por nivel (todos los amarillos y rojos) y lo avisa.

#### Resumen con IA (opcional)

Un modelo de lenguaje de cualquier proveedor con API compatible con OpenAI
(`POST {LLM_BASE_URL}/chat/completions`) puede redactar el resumen de la ruta ya calculada.
No cambia el orden, no despacha ni modifica nada. Variables del `.env`:

| Variable | Contenido |
|---|---|
| `LLM_API_KEY` | key del proveedor; vacía = sin IA |
| `LLM_BASE_URL` | URL base, por ejemplo `https://api.groq.com/openai/v1` |
| `LLM_MODEL` | nombre del modelo, por ejemplo `openai/gpt-oss-120b` |
| `LLM_TIMEOUT` | segundos de espera a la conexión y a la respuesta; vacía = 10 |

Se le envían las paradas en orden (id, tipo, nivel, pronóstico, ubicación y antigüedad de la
lectura), la distancia y los amarillos que quedaron fuera, y devuelve un resumen de hasta 4
líneas. Mientras se espera la respuesta, el bot no atiende botones ni comandos.

Sin key, ante timeout, error de red, HTTP 429 u otra respuesta distinta de 200, o si la
respuesta no es válida, el resumen lo arma el código, termina en "(orden calculado sin IA)" y
el motivo queda en el log. El orden es el mismo.

### Batería baja

Cuando una lectura válida trae `bateria_v` **por debajo de** `BATERIA_BAJA_V` (por defecto
3.3 V; el firmware de Wokwi envía de 3.0 a 4.2 V), el servidor manda una sola alerta
«🔋 Batería baja» por basurero a `TELEGRAM_CHAT_ID`, sin botones. El umbral se cambia con
`BATERIA_BAJA_V` en el `.env`. No se repite hasta que el
voltaje vuelva a 3.3 V o más y luego baje otra vez. Si el servidor se reinicia con la batería
aún baja, avisa una vez más. `/estado` muestra la batería de cada basurero y marca los que
están bajo el umbral. El simulador normal baja de 4.1 V a un piso de 3.3 V, así que no
dispara la alerta; `--bateria-baja [ID]` sí.

### Pronóstico de llenado

Las alertas amarillas y rojas, `/estado` y cada parada de `/ruta` muestran cuánto falta para
el 100 %, por ejemplo `Pronóstico: se llena en ~3 h (16:30)`. La IA recibe ese mismo texto, no
la velocidad.

La velocidad son los puntos por hora desde el último vaciado (como mucho, la última hora),
según el `ts` de las lecturas; el tiempo es `(100 - nivel) / velocidad`.

| Caso | Texto |
|---|---|
| nivel de 98 % o más | `ya está lleno` |
| menos de `PREDICCION_MIN_LECTURAS` lecturas (3; mínimo 2) | `calculando (pocos datos)` |
| velocidad menor a 0.5 puntos por hora, o negativa | `sin llenado notable` |
| menos de 1 minuto / menos de 60 | `se llena en menos de 1 min` / `en ~N min` |
| desde 60 minutos / más de 48 horas | `se llena en ~X h` / `en más de 2 días` |
| más de 100 puntos por hora | antepone `llenado muy rápido:` |

Lleva la hora de llegada de Honduras (UTC-6, 24 horas) y la fecha si no es hoy. Sin lecturas no
se muestra nada. Si la última lectura es vieja, el pronóstico también lo es.

### Agente proactivo (opcional)

Con `AGENTE_PROACTIVO=1`, un hilo revisa los datos cada cierto tiempo y manda **solo a
`TELEGRAM_CHAT_ID`** una ruta marcada como «🤖 Propuesta automática», calculada y guardada
igual que la de `/ruta` y con los mismos botones. No despacha nada: decide el supervisor. Si la
IA falla, el resumen es el de respaldo.

| Variable | Contenido |
|---|---|
| `AGENTE_PROACTIVO` | `1` para activarlo; por defecto `0` |
| `AGENTE_MIN_ROJOS` | rojos sin recolección pendiente que lo disparan; por defecto 2 |
| `AGENTE_COOLDOWN_MIN` | minutos mínimos desde la última propuesta; por defecto 30 |
| `AGENTE_HORA_FIJA` | `HH:MM` de Honduras para proponer una vez al día; vacía = no |
| `AGENTE_REVISION_SEG` | cada cuántos segundos revisa; por defecto 60 |

No propone si:

- hay **cualquier** ruta pendiente (también una pedida con `/ruta`, por vieja que sea: hay que
  aprobarla o rechazarla);
- no pasó el `AGENTE_COOLDOWN_MIN` desde la última ruta, automática o de `/ruta`;
- las paradas son las mismas que las de la última ruta aprobada o rechazada y desde entonces
  ninguna se vació ni cambió de color.

Estas reglas también valen para la hora fija: si en ese momento alguna lo impide, o no hay
paradas, ese día no se envía (queda en el log). Si el servidor arranca pasada la hora, se
espera al día siguiente.

### Preguntas al agente (`/pregunta`)

Solo para los chats de `TELEGRAM_CHAT_ID`, por ejemplo `/pregunta ¿cuál se llena primero?`.
Usa *tool calling* con el mismo `LLM_BASE_URL`, `LLM_API_KEY` y `LLM_MODEL` de abajo; el
modelo tiene que soportar herramientas. Todas son de **solo lectura**:

| Herramienta | Devuelve |
|---|---|
| `estado_basureros()` | nivel, color, pronóstico, antigüedad y pendiente |
| `detalle_basurero(id)` | últimas lecturas, vaciados y alertas de un basurero |
| `ruta_actual()` | última ruta propuesta, paradas y amarillos fuera con su motivo |
| `simular_ruta()` | la ruta que saldría ahora, sin guardarla ni enviarla |

El agente no puede aprobar, despachar ni modificar nada. Como mucho hace 4 llamadas al modelo
y tarda 15 segundos; responde en 6 líneas o menos. Si no puede, contesta
«El agente no pudo responder ahora (motivo)» y el detalle queda en el log. Atiende una
pregunta a la vez por chat, en un hilo aparte: botones y comandos siguen funcionando. La
pregunta y los datos consultados se envían al proveedor del modelo.

### Envío de mensajes

Los mensajes, ubicaciones y ediciones salen por una cola con un hilo propio, en orden, así
que los comandos y botones no esperan a esos envíos. Ante un 429 se espera el `retry_after`;
ante un fallo de red se reintenta 3 veces y se descarta. Con Ctrl+C el servidor intenta
vaciar la cola durante 5 segundos como máximo. La cola vive en memoria.

## Pruebas

```powershell
python -m pytest
```

Hoy son **438 pruebas** y pasan todas. Cubren el servidor, las alertas (incluida la de
batería), el bot, el agente, el simulador, los sketches de Wokwi y los archivos del modelo 3D.

## Contrato MQTT

Tema `ciudadlimpia/basurero/{id}/nivel`, mensaje:
`{"id": 12, "nivel_pct": 92.0, "distancia_cm": 8.0, "bateria_v": 3.9, "ts": "2026-11-28T23:40:00Z"}`

Orden de recolección (la publica el servidor), tema `ciudadlimpia/basurero/{id}/recoleccion`:
`{"id": 12, "asignacion_id": 3, "ts": "2026-11-28T23:45:00Z"}`

La orden se publica retenida (`retain`), así la recibe quien se conecte después. Al completar
o cancelar la asignación se borra con un mensaje vacío retenido, que el dispositivo debe
ignorar. Una cancelación se avisa además, sin retener, en
`ciudadlimpia/basurero/{id}/cancelacion` con el mismo formato.

Estados: verde 0–69, amarillo 70–89, rojo 90–100. Las coordenadas de los basureros
de ejemplo son simuladas (no son la ubicación real de esos lugares).

## Limitaciones del prototipo

- **Coordenadas simuladas:** las ubicaciones de los basureros y de la entrada y salida del
  camión no son reales, y las distancias de la ruta son en línea recta (no por calles).
- **Broker público sin autenticación:** `broker.hivemq.com` lo puede leer y escribir
  cualquiera, y el prefijo `ciudadlimpia` no está protegido. No se deben mandar datos
  sensibles; para un uso real hace falta un broker propio con usuario, contraseña y TLS.
- **Sin hardware físico:** todo corre con el ESP32 simulado en Wokwi y con el simulador de
  Python. Falta calibrar el HC-SR04 y montar la batería y el panel solar reales.
- La cola de mensajes de Telegram y el estado de las alertas viven en memoria: se pierden al
  reiniciar el servidor.
