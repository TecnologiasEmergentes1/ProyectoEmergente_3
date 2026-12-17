"""Punto de entrada del servidor Ciudad Limpia.

Flujo principal:
MQTT -> validación -> SQLite -> motor de alertas -> Telegram

Ejecutar desde la raíz del repo:
    python -m backend.main
"""

import logging
import os
import sys
import threading

from dotenv import load_dotenv

from backend import validacion
from backend.alertas import MotorAlertas
from backend.bot import Bot
from backend.cola import ColaSalida
from backend.db import BaseDatos
from backend.telegram import Telegram
from backend.validacion import prefijo_mqtt

log = logging.getLogger("main")

INTERVALO_REVISION_S = 60
PLAZO_CIERRE_S = 5


def topico_nivel(prefijo: str | None = None) -> str:
    """Tópico MQTT (con wildcard) donde llegan las lecturas de nivel."""
    return f"{prefijo or prefijo_mqtt()}/basurero/+/nivel"


TOPICO = topico_nivel()  # compatibilidad (prefijo por defecto)


def procesar_mensaje(topico: str, payload: bytes, db: BaseDatos, motor: MotorAlertas) -> str:
    """Procesa un mensaje MQTT completo.

    Devuelve: 'ok', 'desconocido', 'duplicado' o 'invalido'.
    """
    basurero_id = validacion.id_desde_topico(topico)
    basurero = db.obtener_basurero(basurero_id) if basurero_id is not None else None
    if basurero is None:
        log.warning("Tema o basurero desconocido: %s", topico)
        return "desconocido"

    try:
        lectura = validacion.validar_lectura(
            payload,
            basurero.altura_cm,
            basurero_id,
            db.existe_lectura,
        )
    except validacion.Duplicado as exc:
        log.info("Descartado: %s", exc)
        return "duplicado"
    except validacion.ErrorValidacion as exc:
        log.warning("Basurero %s lectura inválida: %s", basurero_id, exc)
        motor.lectura_invalida(basurero)
        return "invalido"

    db.guardar_lectura(
        basurero_id,
        lectura.nivel_pct,
        lectura.distancia_cm,
        lectura.bateria_v,
        lectura.ts,
    )
    motor.procesar_lectura(basurero, lectura)
    return "ok"


def _hilo_revision(motor: MotorAlertas, detener: threading.Event):
    """Ejecuta revisiones periódicas (silencio y recordatorios)."""
    while not detener.wait(INTERVALO_REVISION_S):
        for revisar in (motor.revisar_silencio, motor.revisar_pendientes):
            try:
                revisar()
            except Exception:
                log.exception("Error en la revisión periódica")


def _configurar_logging() -> None:
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")  # emojis en consola Windows
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def _conectar_mqtt(cliente, host: str, puerto: int) -> None:
    try:
        cliente.connect(host, puerto)
    except OSError as exc:
        raise SystemExit(f"No se pudo conectar al broker MQTT {host}:{puerto}: {exc}")


def main():
    import paho.mqtt.client as mqtt

    _configurar_logging()
    load_dotenv()

    host = os.getenv("MQTT_HOST", "localhost")
    puerto = int(os.getenv("MQTT_PORT", "1883"))
    topico = topico_nivel()
    ruta_db = os.getenv("DB_PATH", "ciudadlimpia.db")

    db = BaseDatos(ruta_db)
    db.sembrar()

    cola = ColaSalida().iniciar()
    telegram = Telegram(
        os.getenv("TELEGRAM_TOKEN", ""),
        os.getenv("TELEGRAM_CHAT_ID", ""),
        cuadrilla_chat_id=os.getenv("TELEGRAM_CUADRILLA_CHAT_ID", ""),
        cola=cola,
    )
    if not telegram.configurado:
        log.warning(
            "TELEGRAM_TOKEN/TELEGRAM_CHAT_ID vacíos: las alertas solo se mostrarán en consola"
        )

    cliente = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)

    def publicar(topico_pub: str, payload: str, retain: bool):
        # QoS 1: si el broker está caído, paho la envía al reconectar.
        cliente.publish(topico_pub, payload, qos=1, retain=retain)

    motor = MotorAlertas(db, telegram, publicar=publicar)

    def on_connect(cliente_mqtt, _userdata, _flags, reason_code, _properties=None):
        if reason_code == 0:
            log.info("Conectado a MQTT %s:%s; suscrito a %s", host, puerto, topico)
            cliente_mqtt.subscribe(topico)
        else:
            log.error("Conexión MQTT rechazada: %s", reason_code)

    def on_message(_cliente_mqtt, _userdata, msg):
        try:
            procesar_mensaje(msg.topic, msg.payload, db, motor)
        except Exception:
            log.exception("Error procesando mensaje de %s", msg.topic)

    cliente.on_connect = on_connect
    cliente.on_message = on_message
    _conectar_mqtt(cliente, host, puerto)

    detener = threading.Event()
    threading.Thread(target=_hilo_revision, args=(motor, detener), daemon=True).start()

    if telegram.configurado:
        bot = Bot(telegram, db, motor)
        threading.Thread(target=bot.correr, args=(detener,), daemon=True).start()
        log.info("Bot de Telegram activo (long polling)")

    try:
        cliente.loop_forever()
    except KeyboardInterrupt:
        log.info("Detenido")
    finally:
        detener.set()
        cola.cerrar(PLAZO_CIERRE_S)  # deja salir mensajes pendientes


if __name__ == "__main__":
    main()
