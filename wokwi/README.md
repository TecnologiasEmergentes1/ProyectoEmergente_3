# Basureros en Wokwi

Un proyecto de Wokwi por basurero de `backend/db.py`:

| Carpeta | Basurero | Altura | Distancia inicial | Arranca en |
|---|---|---|---|---|
| `basurero1/` | Parque Central (Catedral) | 100 cm | 80 cm | verde (20 %) |
| `basurero2/` | UNAH Ciudad Universitaria | 120 cm | 30 cm | amarillo (75 %) |
| `basurero3/` | Parque La Leona | 80 cm | 4 cm | rojo (95 %) |
| `basurero4/` | Punto simulado cercano | 100 cm | 50 cm | verde (50 %) |
| `basurero5/` | Punto simulado lejano | 100 cm | 15 cm | amarillo (85 %) |

Los 4 y 5 son puntos simulados para probar las rutas del agente (ver `backend/db.py`).

Los cinco `sketch.ino` son iguales salvo `BASURERO_ID` y `ALTURA_CM`. Un cambio en el
firmware se copia a los cinco; `python -m pytest` falla si no coinciden o si la altura no
es la de la BD.

## Abrir un basurero en wokwi.com

1. Nuevo proyecto **ESP32** en <https://wokwi.com>.
2. Pegar `sketch.ino` y `diagram.json` en sus pestañas.
3. Agregar la pestaña `libraries.txt` (menú del administrador de librerías) con su contenido
   (`PubSubClient`, `ArduinoJson`).
4. ▶ Iniciar. En el monitor serie se ve la conexión a Wi-Fi, a MQTT y cada publicación.

Para que el servidor reciba las lecturas, debe usar el mismo broker que el firmware
(`broker.hivemq.com`): en `.env`, `MQTT_HOST=broker.hivemq.com`.

## Circuito

| Componente | Pin del ESP32 |
|---|---|
| HC-SR04 TRIG / ECHO | 5 / 18 |
| Potenciómetro (batería simulada, 3,0–4,2 V) | 34 |
| LED verde / amarillo / rojo | 25 / 26 / 27 |
| LED azul (recolección pendiente) | 32 |

En hardware real el ECHO del HC-SR04 sale a 5 V y el ESP32 tolera 3,3 V: hace falta un
divisor de tensión. En Wokwi no importa.

## Qué probar

- **Nivel**: clic en el sensor y mover el deslizante de distancia. Menos distancia = más
  lleno. Los LEDs siguen los estados del servidor: verde 0–69, amarillo 70–89, rojo 90–100.
- **Recolección**: con el basurero en amarillo o rojo, tocar **🚛 Enviar a recolectar** en
  Telegram. Se enciende el LED azul. Al subir la distancia (vaciado: caída de más de 40
  puntos, o 15 % o menos con la orden pendiente) el servidor completa la asignación y el
  azul se apaga. También se apaga con `/cancelar <id>`.
- **Falla del sensor**: llevar la distancia por encima de la altura + 5 cm (p. ej. 400 cm).
  El LED rojo parpadea; el servidor rechaza las lecturas y a la 3.ª seguida avisa
  «sensor con falla».
- **Batería**: girar el potenciómetro.
- **Sin comunicación**: detener la simulación; a los 30 min el servidor avisa.

Con varios basureros a la vez hace falta una pestaña por cada uno. Si el navegador frena las
pestañas ocultas y un basurero deja de publicar, usar el simulador de Python como respaldo.
