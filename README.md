# Ciudad Limpia

Monitoreo del nivel de llenado de basureros (sensor ultrasónico + ESP32 → MQTT).
Un servidor Python valida y guarda las lecturas y envía alertas por Telegram.
Mientras no haya hardware, `simulador/` publica lecturas falsas.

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
```

## Pruebas

```powershell
python -m pytest
```

## Contrato MQTT

Tema `ciudadlimpia/basurero/{id}/nivel`, mensaje:
`{"id": 12, "nivel_pct": 92.0, "distancia_cm": 8.0, "bateria_v": 3.9, "ts": "2026-11-28T23:40:00Z"}`

Estados: verde 0–69, amarillo 70–89, rojo 90–100. Las coordenadas de los basureros
de ejemplo son aproximadas.
