"""Servidor: MQTT -> validación -> SQLite -> alertas (Telegram).
Ejecutar desde la raíz del repo:  python -m backend.main"""
import logging
import os
import sys
import threading

from dotenv import load_dotenv

from backend import validacion
from backend.alertas import MotorAlertas
from backend.bot import Bot
from backend.db import BaseDatos
from backend.telegram import Telegram

log = logging.getLogger("main")
TOPICO = "ciudadlimpia/basurero/+/nivel"
INTERVALO_REVISION_S = 60


def procesar_mensaje(topico: str, payload: bytes, db: BaseDatos,
                     motor: MotorAlertas) -> str:
    """Pipeline completo de un mensaje. Devuelve 'ok' o el motivo de descarte."""
    bid = validacion.id_desde_topico(topico)
    basurero = db.obtener_basurero(bid) if bid is not None else None
    if basurero is None:
        log.warning("Tema o basurero desconocido: %s", topico)
        return "desconocido"
    try:
        lectura = validacion.validar_lectura(
            payload, basurero.altura_cm, bid, db.existe_lectura)
    except validacion.Duplicado as e:
        log.info("Descartado: %s", e)
        return "duplicado"
    except validacion.ErrorValidacion as e:
        log.warning("Basurero %s lectura inválida: %s", bid, e)
        motor.lectura_invalida(basurero)
        return "invalido"
    db.guardar_lectura(bid, lectura.nivel_pct, lectura.distancia_cm,
                       lectura.bateria_v, lectura.ts)
    motor.procesar_lectura(basurero, lectura)
    return "ok"


def _hilo_silencio(motor: MotorAlertas, detener: threading.Event):
    while not detener.wait(INTERVALO_REVISION_S):
        try:
            motor.revisar_silencio()
        except Exception:
            log.exception("Error en la revisión de silencio")


def main():
    import paho.mqtt.client as mqtt

    sys.stderr.reconfigure(encoding="utf-8", errors="replace")  # emojis en consola Windows
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    load_dotenv()
    host = os.getenv("MQTT_HOST", "localhost")
    puerto = int(os.getenv("MQTT_PORT", "1883"))
    db = BaseDatos(os.getenv("DB_PATH", "ciudadlimpia.db"))
    db.sembrar()
    tg = Telegram(os.getenv("TELEGRAM_TOKEN", ""), os.getenv("TELEGRAM_CHAT_ID", ""))
    if not tg.configurado:
        log.warning("TELEGRAM_TOKEN/TELEGRAM_CHAT_ID vacíos: las alertas solo "
                    "se mostrarán en consola")
    motor = MotorAlertas(db, tg)

    detener = threading.Event()
    threading.Thread(target=_hilo_silencio, args=(motor, detener),
                     daemon=True).start()
    if tg.configurado:
        threading.Thread(target=Bot(tg, db, motor).correr, args=(detener,),
                         daemon=True).start()
        log.info("Bot de Telegram activo (long polling)")

    cliente = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)

    def on_connect(c, _u, _f, rc, _p=None):
        if rc == 0:
            log.info("Conectado a MQTT %s:%s; suscrito a %s", host, puerto, TOPICO)
            c.subscribe(TOPICO)
        else:
            log.error("Conexión MQTT rechazada: %s", rc)

    def on_message(_c, _u, msg):
        try:
            procesar_mensaje(msg.topic, msg.payload, db, motor)
        except Exception:
            log.exception("Error procesando mensaje de %s", msg.topic)

    cliente.on_connect = on_connect
    cliente.on_message = on_message
    try:
        cliente.connect(host, puerto)
    except OSError as e:
        raise SystemExit(f"No se pudo conectar al broker MQTT {host}:{puerto}: {e}")
    try:
        cliente.loop_forever()
    except KeyboardInterrupt:
        log.info("Detenido")
    finally:
        detener.set()


if __name__ == "__main__":
    main()
