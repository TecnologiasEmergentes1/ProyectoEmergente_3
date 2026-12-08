"""Respuesta inmediata a botones, tiempo transcurrido, /cancelar, vaciado por
nivel bajo y orden MQTT retenida. Sin red."""
import threading

import pytest

from backend.alertas import MotorAlertas, texto_transcurrido
from backend.bot import COMANDOS, Bot
from backend.telegram import Telegram
from simulador.simulador import Simulacion
from tests.test_recoleccion import (ALERTAS, CUADRILLA, SesionFalsa, asignaciones,
                                    boton, fallar_sensor, leer_nivel, msg)
from tests.test_recoleccion import bot, publicados, sesion, tg  # noqa: F401 (fixtures)

ORDEN = "ciudadlimpia/basurero/1/recoleccion"
CANCELACION = "ciudadlimpia/basurero/1/cancelacion"


# ---- 1. answerCallbackQuery va primero ----
@pytest.fixture
def eventos(tg, motor, sesion):
    """Orden real entre las llamadas a Telegram y las publicaciones MQTT."""
    lista = []
    post = sesion.post

    def post_anotado(url, json=None, timeout=None):
        lista.append(url.rsplit("/", 1)[1])
        return post(url, json=json, timeout=timeout)
    sesion.post = post_anotado
    return lista


@pytest.fixture
def bot_anotado(tg, db, motor, eventos):
    motor.publicar = lambda *a: eventos.append("mqtt")
    return Bot(tg, db, motor)


def test_enviar_responde_antes_de_editar_publicar_y_avisar(bot_anotado, motor, db,
                                                           eventos):
    leer_nivel(motor, db, 92)
    eventos.clear()
    bot_anotado.procesar_update(boton())
    assert eventos == ["answerCallbackQuery", "mqtt", "editMessageText",
                       "sendMessage", "sendLocation"]
    eventos.clear()
    bot_anotado.procesar_update(boton())            # ya pendiente
    assert eventos == ["answerCallbackQuery", "editMessageReplyMarkup"]


def test_confirmacion_manual_responde_antes_de_publicar(bot_anotado, motor, db, b1,
                                                        eventos):
    leer_nivel(motor, db, 92)
    bot_anotado.procesar_update(boton())
    fallar_sensor(motor, b1)
    eventos.clear()
    bot_anotado.procesar_update(boton("manual"))
    assert eventos == ["answerCallbackQuery", "mqtt", "editMessageText"]


@pytest.mark.parametrize("update", [
    boton(accion="otra"), boton(bid="abc"), boton(bid=99),
    boton(accion="recolectado"), boton("manual"),
    {"update_id": 3, "callback_query": {"id": "cb"}},   # sin mensaje
])
def test_toda_pulsacion_recibe_respuesta_en_primer_lugar(bot, sesion, update):
    bot.procesar_update(update)
    assert sesion.llamadas[0][0] == "answerCallbackQuery"
    assert len(sesion.de("answerCallbackQuery")) == 1


def test_un_envio_lento_de_alertas_no_frena_al_boton(db, reloj, b1):
    """Mientras Telegram tarda en enviar una alerta, el motor sigue libre."""
    resultados = []

    class NotificadorLento:
        def enviar_alerta(self, basurero, *a):
            hilo = threading.Thread(
                target=lambda: resultados.append(
                    motor.asignar_recoleccion(basurero, "Ana", ALERTAS)[0]),
                daemon=True)
            hilo.start()
            hilo.join(timeout=2)        # el envío "no termina" hasta que responda

    motor = MotorAlertas(db, NotificadorLento(), reloj=reloj)
    leer_nivel(motor, db, 92)
    assert resultados == ["creada"]


# ---- 2. tiempo transcurrido ----
@pytest.mark.parametrize("segundos, texto", [
    (0, "0 segundos"), (1, "1 segundo"), (25, "25 segundos"), (59.9, "59 segundos"),
    (60, "1 minuto"), (25 * 60 + 30, "25 minutos"), (3599, "59 minutos"),
    (3600, "1 hora"), (3660, "1 hora y 1 minuto"), (7500, "2 horas y 5 minutos"),
])
def test_texto_transcurrido(segundos, texto):
    assert texto_transcurrido(segundos) == texto


def test_confirmacion_en_segundos(bot, motor, db, notif, reloj):
    leer_nivel(motor, db, 92)
    bot.procesar_update(boton())
    reloj.avanzar(seconds=25)
    leer_nivel(motor, db, 5)
    assert notif.avisos[-1].endswith("25 segundos después de la asignación")


# ---- 3. /cancelar ----
def cancelar(texto="/cancelar 1", chat=ALERTAS, quien="Beto"):
    update = msg(texto, chat)
    update["message"]["from"] = {"first_name": quien}
    return update


def test_cancelar_marca_avisa_y_publica(bot, motor, db, sesion, publicados, reloj, b1):
    leer_nivel(motor, db, 92)
    bot.procesar_update(boton())
    publicados.clear()
    sesion.llamadas.clear()
    reloj.avanzar(minutes=3)
    bot.procesar_update(cancelar())
    assert asignaciones(db) == [(1, "Ana", ALERTAS, "cancelada", None, None)]
    assert db.contar("vaciados") == 0
    esperado = (f"❌ Recolección cancelada por Beto: Basurero {b1.nombre} (#1), "
                "enviada a las 06:00")
    assert [(d["chat_id"], d["text"]) for d in sesion.de("sendMessage")] == [
        (str(ALERTAS), esperado), (str(CUADRILLA), esperado)]
    assert publicados == [
        (CANCELACION, {"id": 1, "asignacion_id": 1, "ts": "2026-11-28T12:03:00Z"}, False),
        (ORDEN, None, True)]


def test_despues_de_cancelar_se_puede_enviar_de_nuevo(bot, motor, db):
    leer_nivel(motor, db, 92)
    bot.procesar_update(boton())
    bot.procesar_update(cancelar("/cancelar@CiudadLimpiaBot #1", chat=CUADRILLA))
    bot.procesar_update(boton())
    assert [a[3] for a in asignaciones(db)] == ["cancelada", "pendiente"]


def test_despues_de_cancelar_vuelve_a_repetirse_el_rojo(bot, motor, db, notif, reloj):
    leer_nivel(motor, db, 92)
    bot.procesar_update(boton())
    bot.procesar_update(cancelar())
    reloj.avanzar(minutes=60)
    leer_nivel(motor, db, 95)
    assert notif.tipos() == ["rojo", "rojo"] and motor.revisar_pendientes() == []


@pytest.mark.parametrize("texto, respuesta", [
    ("/cancelar", "Uso: /cancelar"), ("/cancelar uno", "Uso: /cancelar"),
    ("/cancelar 1 2", "Uso: /cancelar"), ("/cancelar 99", "No existe"),
    ("/cancelar 2", "No hay una recolección pendiente"),
])
def test_cancelar_sin_nada_que_cancelar(bot, db, sesion, publicados, texto, respuesta):
    bot.procesar_update(cancelar(texto))
    [enviado] = sesion.textos()
    assert respuesta in enviado and publicados == []


def test_cancelar_desde_chat_extraño_no_hace_nada(bot, motor, db):
    leer_nivel(motor, db, 92)
    bot.procesar_update(boton())
    bot.procesar_update(cancelar(chat=999))
    assert asignaciones(db)[0][3] == "pendiente"


def test_cancelar_esta_en_comandos_y_en_la_ayuda(bot):
    assert "cancelar" in [c for c, _ in COMANDOS]
    assert "/cancelar" in bot.texto_ayuda()


# ---- 4. nivel de 15 % o menos con asignación pendiente ----
@pytest.mark.parametrize("final", [15, 12])
def test_bajada_gradual_hasta_15_completa(bot, motor, db, notif, final):
    leer_nivel(motor, db, 75)
    bot.procesar_update(boton())
    leer_nivel(motor, db, 45)                     # baja 30
    leer_nivel(motor, db, final)                  # baja 30 o 33
    assert asignaciones(db)[0][3] == "completada" and db.contar("vaciados") == 1
    assert f"de 45 % a {final} %" in notif.avisos[-1]


def test_16_no_alcanza(bot, motor, db):
    leer_nivel(motor, db, 75)
    bot.procesar_update(boton())
    leer_nivel(motor, db, 45)
    leer_nivel(motor, db, 16)
    assert asignaciones(db)[0][3] == "pendiente" and db.contar("vaciados") == 0


def test_nivel_bajo_sin_asignacion_no_es_vaciado(motor, db):
    leer_nivel(motor, db, 45)
    leer_nivel(motor, db, 10)
    assert db.contar("vaciados") == 0


def test_lecturas_bajas_siguientes_no_duplican(bot, motor, db, notif):
    leer_nivel(motor, db, 75)
    bot.procesar_update(boton())
    for nivel in (45, 14, 10, 8):
        leer_nivel(motor, db, nivel)
    assert db.contar("vaciados") == 1 and len(notif.avisos) == 1


# ---- 5. orden retenida ----
def test_el_vaciado_borra_la_orden_retenida(bot, motor, db, publicados):
    leer_nivel(motor, db, 92)
    bot.procesar_update(boton())
    leer_nivel(motor, db, 5)
    assert [(t, p is None, r) for t, p, r in publicados] == [
        (ORDEN, False, True), (ORDEN, True, True)]


def test_la_confirmacion_manual_borra_la_orden_retenida(bot, motor, db, b1, publicados):
    leer_nivel(motor, db, 92)
    bot.procesar_update(boton())
    fallar_sensor(motor, b1)
    bot.procesar_update(boton("manual"))
    assert publicados[-1] == (ORDEN, None, True)


def test_vaciado_sin_asignacion_no_publica(motor, db, publicados):
    leer_nivel(motor, db, 92)
    leer_nivel(motor, db, 5)
    assert publicados == []


def test_si_ya_se_completo_no_se_retiene_una_orden_vieja(motor, db, b1, publicados):
    """El sensor confirma entre la asignación y la publicación de la orden."""
    leer_nivel(motor, db, 92)
    motor.asignar_recoleccion(b1, "Ana", ALERTAS)
    leer_nivel(motor, db, 5)
    motor.sincronizar_orden(1)
    assert [p for _, p, _ in publicados] == [None, None]


def test_el_simulador_ignora_el_mensaje_vacio():
    sim = Simulacion()
    assert sim.recibir_orden(ORDEN, b"") is None and sim.camiones == {}


def test_el_simulador_cancela_el_camion():
    sim = Simulacion(reloj=lambda: 100.0)
    sim.recibir_orden(ORDEN, b"{}")
    assert sim.cancelar(ORDEN) is False             # no es una cancelación
    assert sim.cancelar(CANCELACION) is True and sim.camiones == {}
    assert sim.cancelar(CANCELACION) is False
