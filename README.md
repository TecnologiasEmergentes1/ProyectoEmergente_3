# Ciudad Limpia

Monitoreo del nivel de llenado de basureros (sensor ultrasónico + ESP32 → MQTT).
Un servidor Python valida y guarda las lecturas y envía alertas por Telegram.
Mientras no haya hardware, `wokwi/` simula los tres basureros con un ESP32 en Wokwi
(ver [wokwi/README.md](wokwi/README.md)) y `simulador/` publica lecturas falsas desde Python.

## Preparación (Windows / PowerShell)

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env     # y completa TELEGRAM_TOKEN / TELEGRAM_CHAT_ID (opcional)
```

Se necesita un broker MQTT en `MQTT_HOST:MQTT_PORT`. Para desarrollo se puede usar
`broker.hivemq.com` (público, puerto 1883). En brokers públicos, usá un `MQTT_PREFIJO`
propio (ej. `ciudadlimpia-g3-xyz`) para no chocar con otros equipos.
Para pruebas locales también podés usar [Mosquitto](https://mosquitto.org/download/).
Sin token de Telegram el servidor funciona igual y las alertas salen solo por consola.

## Ejecutar (desde la raíz del repo, cada uno en su terminal)

```powershell
python -m backend.main                      # servidor
python -m simulador.simulador               # publica cada 5 s
python -m simulador.simulador --rapido --intervalo 2   # alertas en pocos minutos
python -m simulador.simulador --falla       # el basurero 1 envía lecturas inválidas
python -m simulador.simulador --silencio 2  # el basurero 2 deja de reportar
python -m simulador.simulador --auto-vaciar # los llenos se vacían solos
```

### Simulador Wokwi (ESP32)

Los proyectos están en `wokwi/basurero1..3/` (un proyecto por basurero). Abrí cada uno en
[Wokwi](https://wokwi.com) (ESP32), copiá `sketch.ino`, `diagram.json` y `libraries.txt`.
Antes de correr, verificá que `MQTT_PREFIJO` del firmware coincida con el `.env` del backend.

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

Comandos: `/estado`, `/criticos` (rojos, de mayor a menor), `/pendientes`, `/cancelar <id_basurero>`, `/ruta`, `/ayuda`, `/start`.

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

Se le envían las paradas en orden (id, tipo, nivel, velocidad, ubicación y antigüedad de la
lectura), la distancia y los amarillos que quedaron fuera, y devuelve un resumen de hasta 4
líneas. Mientras se espera la respuesta, el bot no atiende botones ni comandos.

Sin key, ante timeout, error de red, HTTP 429 u otra respuesta distinta de 200, o si la
respuesta no es válida, el resumen lo arma el código, termina en "(orden calculado sin IA)" y
el motivo queda en el log. El orden es el mismo.

### Envío de mensajes

Los mensajes, ubicaciones y ediciones salen por una cola con un hilo propio, en orden, así
que los comandos y botones no esperan a esos envíos. Ante un 429 se espera el `retry_after`;
ante un fallo de red se reintenta 3 veces y se descarta. Con Ctrl+C el servidor intenta
vaciar la cola durante 5 segundos como máximo. La cola vive en memoria.

## Pruebas

```powershell
python -m pytest
```

## Contrato MQTT

El prefijo se configura con `MQTT_PREFIJO` (por defecto `ciudadlimpia`).

Tema `{MQTT_PREFIJO}/basurero/{id}/nivel`, mensaje:
`{"id": 12, "nivel_pct": 92.0, "distancia_cm": 8.0, "bateria_v": 3.9, "ts": "2026-11-28T23:40:00Z"}`

Orden de recolección (la publica el servidor), tema `{MQTT_PREFIJO}/basurero/{id}/recoleccion`:
`{"id": 12, "asignacion_id": 3, "ts": "2026-11-28T23:45:00Z"}`

La orden se publica retenida (`retain`), así la recibe quien se conecte después. Al completar
o cancelar la asignación se borra con un mensaje vacío retenido, que el dispositivo debe
ignorar. Una cancelación se avisa además, sin retener, en
`{MQTT_PREFIJO}/basurero/{id}/cancelacion` con el mismo formato.

Estados: verde 0–69, amarillo 70–89, rojo 90–100. Las coordenadas de los basureros
de ejemplo son simuladas (no son la ubicación real de esos lugares).
