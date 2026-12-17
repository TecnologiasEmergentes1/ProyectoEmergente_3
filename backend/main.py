"""Servidor: MQTT -> validación -> SQLite -> alertas (Telegram).
Ejecutar desde la raíz del repo:  python -m backend.main"""
import logging
import os
import sys
import threading

from dotenv import load_dotenv

from backend import datos, proactivo, validacion
from backend.alertas import MotorAlertas, ahora_utc
from backend.bot import Bot
from backend.cola import ColaSalida
from backend.db import BaseDatos
from backend.telegram import Telegram

log = logging.getLogger("main")
TOPICO = "ciudadlimpia/basurero/+/nivel"
INTERVALO_REVISION_S = 60
PLAZO_CIERRE_S = 5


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
    if not db.guardar_lectura(bid, lectura.nivel_pct, lectura.distancia_cm,
                              lectura.bateria_v, lectura.ts):
        # Otra copia se guardó entre la validación y este insert.
        log.info("Descartado: lectura duplicada (%s, %s)", bid, lectura.ts)
        return "duplicado"
    motor.procesar_lectura(basurero, lectura)
    return "ok"


def _hilo_revision(motor: MotorAlertas, detener: threading.Event):
    while not detener.wait(INTERVALO_REVISION_S):
        for revisar in (motor.revisar_silencio, motor.revisar_pendientes):
            try:
                revisar()
            except Exception:
                log.exception("Error en la revisión periódica")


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
    cola = ColaSalida().iniciar()
    tg = Telegram(os.getenv("TELEGRAM_TOKEN", ""), os.getenv("TELEGRAM_CHAT_ID", ""),
                  cuadrilla_chat_id=os.getenv("TELEGRAM_CUADRILLA_CHAT_ID", ""),
                  cola=cola,
                  predecir=lambda bid, nivel: datos.pronostico_de(
                      db, bid, nivel, ahora_utc()))
    if not tg.configurado:
        log.warning("TELEGRAM_TOKEN/TELEGRAM_CHAT_ID vacíos: las alertas solo "
                    "se mostrarán en consola")
    cliente = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)

    def publicar(topico: str, payload: str, retain: bool):
        # QoS 1: si el broker está caído, paho la envía al reconectar.
        cliente.publish(topico, payload, qos=1, retain=retain)

    motor = MotorAlertas(db, tg, publicar=publicar)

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
    detener = threading.Event()
    threading.Thread(target=_hilo_revision, args=(motor, detener),
                     daemon=True).start()
    agente_auto = None
    if tg.configurado:
        bot = Bot(tg, db, motor)
        threading.Thread(target=bot.correr, args=(detener,), daemon=True).start()
        log.info("Bot de Telegram activo (long polling)")
        config = proactivo.leer_config()
        if config.activo:
            agente_auto = proactivo.AgenteProactivo(bot, config).iniciar(detener)
            log.info("Agente proactivo activo: revisa cada %s s", config.revision_seg)
    try:
        cliente.loop_forever()
    except KeyboardInterrupt:
        log.info("Detenido")
    finally:
        detener.set()
        if agente_auto:
            agente_auto.esperar_cierre(1)  # que no encole después del cierre
        cola.cerrar(PLAZO_CIERRE_S)  # que salgan los mensajes pendientes


if __name__ == "__main__":
    main()
