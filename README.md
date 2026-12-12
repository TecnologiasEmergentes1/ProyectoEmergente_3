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

Se necesita un broker MQTT en `MQTT_HOST:MQTT_PORT` (por ejemplo [Mosquitto](https://mosquitto.org/download/)).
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

`/ruta` propone qué basureros visitar (amarillos y rojos sin recolección pendiente, de mayor
a menor nivel) con botones **✅ Aprobar y enviar** y **❌ Rechazar**. No se envía nada hasta
aprobarla. La lógica está en `backend/agente.py` (`proponer_ruta`), con el formato de
entrada y salida documentado para reemplazarla por una versión con LLM.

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

Tema `ciudadlimpia/basurero/{id}/nivel`, mensaje:
`{"id": 12, "nivel_pct": 92.0, "distancia_cm": 8.0, "bateria_v": 3.9, "ts": "2026-11-28T23:40:00Z"}`

Orden de recolección (la publica el servidor), tema `ciudadlimpia/basurero/{id}/recoleccion`:
`{"id": 12, "asignacion_id": 3, "ts": "2026-11-28T23:45:00Z"}`

La orden se publica retenida (`retain`), así la recibe quien se conecte después. Al completar
o cancelar la asignación se borra con un mensaje vacío retenido, que el dispositivo debe
ignorar. Una cancelación se avisa además, sin retener, en
`ciudadlimpia/basurero/{id}/cancelacion` con el mismo formato.

Estados: verde 0–69, amarillo 70–89, rojo 90–100. Las coordenadas de los basureros
de ejemplo son aproximadas.
