# Ciudad Limpia — contexto para Claude

Proyecto grupal de la clase de Tecnologías Emergentes. Monitorea el nivel de llenado de
basureros de Tegucigalpa: sensor HC-SR04 + ESP32 → MQTT → servidor Python (validación,
SQLite, alertas) → bot de Telegram para supervisor y cuadrilla. Ver `README.md`.

Respondé y comentá el código en español. Los mensajes del bot usan voseo («tocá», «probá»):
mantenelo.

## Mi parte

Estoy a cargo del **punto 1: simulador del basurero en Wokwi** (prioridad más alta), y de
dejarlo conectado con el backend (punto 2). Otros compañeros hacen el agente de IA, la
página web, RA y la documentación. El comando `/ruta` del bot lo conecta otra persona:
no lo toques salvo que te lo pida.

Trabajo en una rama propia (`simulador-wokwi`), nunca directo en `main`: el equipo usa
pull requests.

## Estructura

- `backend/main.py` — arranque: MQTT → `procesar_mensaje` → BD → `MotorAlertas`.
- `backend/validacion.py` — reglas que rechazan lecturas (ver abajo).
- `backend/alertas.py` — alertas, vaciados, recordatorios, órdenes MQTT retenidas.
- `backend/bot.py`, `telegram.py`, `cola.py` — bot y envío a Telegram.
- `backend/db.py` — SQLite; `BASUREROS_EJEMPLO` con las alturas.
- `backend/agente.py` — `proponer_ruta` (reglas fijas; otro compañero la pasa a LLM).
- `simulador/simulador.py` — sensores falsos en Python; respaldo para la demo.
- `wokwi/basurero{1..5}/` — un proyecto Wokwi por basurero: `sketch.ino`, `diagram.json`,
  `libraries.txt`. Guía de uso en `wokwi/README.md`.
- `web/ar/` — realidad aumentada (punto 6 de la consigna). `modelo/basurero.py` genera con
  Blender el `.blend`, `.glb`, `.usdz` y el póster. Estado y pasos siguientes en
  `web/ar/README.md`. Rama `realidad-aumentada`.
- `tests/` — pytest. **`python -m pytest` debe pasar completo siempre** (403 pruebas hoy).

## Contrato MQTT (no cambiarlo: el servidor rechaza otro formato)

Tema: `{prefijo}/basurero/{id}/nivel`. Mensaje:
`{"id":1,"nivel_pct":72.5,"distancia_cm":27.5,"bateria_v":3.9,"ts":"2026-12-08T03:00:00Z"}`

- `id` entero e igual al del tema; `ts` ISO 8601 en UTC.
- Rechazos (cuentan como falla; a la 3.ª seguida, alerta «sensor con falla»): JSON roto,
  campo faltante, `nivel_pct` fuera de 0–100, `distancia_cm` negativa o mayor que
  `altura + 5`. Mismo `(id, ts)` = duplicado, se descarta sin contar como falla.
- Estados: verde 0–69, amarillo 70–89, rojo 90–100. Vaciado: caída de más de 40 puntos.
- Sin lecturas 30 min → alerta «sin comunicación».
- Órdenes que publica el servidor: `{prefijo}/basurero/{id}/recoleccion` (retenida) y
  `{prefijo}/basurero/{id}/cancelacion`.

Alturas en la BD (el firmware usa la misma en `ALTURA_CM`): basurero 1 → 100 cm,
2 → 120 cm, 3 → 80 cm, 4 y 5 (puntos simulados para rutas) → 100 cm.

## Firmware Wokwi (`wokwi/basurero*/sketch.ino`)

- Wokwi-GUEST (canal 6), NTP con `configTime`, WiFi + PubSubClient + ArduinoJson.
- Constantes arriba: `BASURERO_ID`, `ALTURA_CM`, `MQTT_PREFIJO`, `INTERVALO_MS`.
  Los cinco sketches son idénticos salvo `BASURERO_ID` y `ALTURA_CM`: un cambio se copia a
  los cinco. `tests/test_wokwi.py` verifica eso, las alturas de la BD, los umbrales y el margen.
- Pines: TRIG 5, ECHO 18, potenciómetro de batería en GPIO 34 (ADC1; el ADC2 no anda con
  Wi-Fi), LEDs 25/26/27 verde/amarillo/rojo, LED azul 32 (recolección pendiente).
- Se suscribe a `recoleccion` y `cancelacion`: orden retenida → azul encendido; mensaje
  vacío o cancelación de esa asignación → apagado. Con falla (sin eco o distancia >
  altura + 5) parpadea el rojo.
- El nivel se limita a 0–100 pero la distancia se envía real; sin eco se manda `-1`.
  Así la prueba de «falla de sensor» funciona con el deslizante > altura + 5 cm.
- Reconexión de Wi-Fi/MQTT sin bloquear. Id de cliente MQTT con sufijo aleatorio: en
  Wokwi los ESP32 comparten MAC y con el mismo id se desconectan entre sí.
- Pendiente opcional: deep sleep entre lecturas.

## Próximo trabajo: punto 2 (prefijo MQTT configurable)

Hoy `ciudadlimpia` está fijo en `backend/main.py`, `backend/alertas.py`
(`topico_recoleccion`, `topico_cancelacion`), `backend/validacion.py` (regex `_TOPICO`) y
`simulador/simulador.py` (tópicos y regex).

1. Variable `MQTT_PREFIJO` en `.env` y `.env.example` (por defecto `ciudadlimpia`).
2. Servidor suscrito a `{MQTT_PREFIJO}/basurero/+/nivel`, y órdenes/cancelaciones con el
   mismo prefijo.
3. Simulador de Python con el mismo prefijo (sigue siendo el respaldo de la demo).
4. `MQTT_HOST=broker.hivemq.com` para desarrollo. Usar un prefijo propio (p. ej.
   `ciudadlimpia-g3-xyz`): el broker público lo ve cualquiera, no mandar datos sensibles.
5. Pruebas nuevas para el prefijo configurable; `python -m pytest` completo en verde.
6. Actualizar `README.md`.
7. Si da tiempo: HiveMQ Cloud con usuario y contraseña (en `.env`, nunca en el código).

Después: pruebas del flujo completo con Wokwi (punto 3), anotando fecha, hora, resultado y
captura de cada una para el documento.

## Cómo trabajar

- Antes de cambiar algo, leé el código involucrado y sus pruebas.
- Corré `python -m pytest` después de cada cambio.
- No subas `.env` ni claves. No hagas push ni merge sin que te lo pida.
- Entorno: Windows / PowerShell, `.venv` con Python 3.13 (ver README).
