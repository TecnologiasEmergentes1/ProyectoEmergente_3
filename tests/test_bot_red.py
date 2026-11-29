"""Pruebas de robustez del polling, del error 400 "not modified" y de la
deduplicación de vaciados (columna origen). Sin red."""
import logging
import sqlite3
import threading
import time

import pytest

from backend.bot import Bot
from backend.db import BaseDatos
from backend.telegram import BOTON_AUSENTE, BOTON_ERROR, BOTON_QUITADO, Telegram
from tests.conftest import lectura

AUTORIZADO = 111


class SesionFalsa:
    """errores_get: cuántas llamadas a getUpdates fallan con ConnectionError
    antes de funcionar. respuestas: {metodo: (status, texto)} para forzar HTTP."""

    def __init__(self, updates=None, fallar=False, errores_get=0, respuestas=None):
        self.llamadas = []
        self.updates = updates or []
        self.fallar = fallar
        self.errores_get = errores_get
        self.respuestas = respuestas or {}

    def post(self, url, json=None, timeout=None):
        metodo = url.rsplit("/", 1)[1]
        self.llamadas.append((metodo, json))
        if self.fallar:
            raise ConnectionError("sin red")
        if metodo == "getUpdates" and self.errores_get > 0:
            self.errores_get -= 1
            raise ConnectionError("sin red")
        resultado = True
        if metodo == "getUpdates":
            resultado, self.updates = self.updates, []
            if not resultado:
                time.sleep(0.01)  # como el long polling real: no gira en caliente
        status, texto = self.respuestas.get(metodo, (200, ""))

        class R:
            status_code, text = status, texto

            def json(_):
                return {"ok": True, "result": resultado}
        return R()

    def de(self, metodo):
        return [d for m, d in self.llamadas if m == metodo]


def msg(texto, chat=AUTORIZADO):
    return {"update_id": 1, "message": {"chat": {"id": chat}, "text": texto}}


def boton(bid=1, chat=AUTORIZADO):
    return {"update_id": 2, "callback_query": {
        "id": "cb1", "from": {"id": 5, "first_name": "Ana"},
        "data": f"recolectado:{bid}",
        "message": {"message_id": 77, "chat": {"id": chat}}}}


@pytest.fixture
def sesion():
    return SesionFalsa()


@pytest.fixture
def bot(sesion, db, motor):
    return Bot(Telegram("T", str(AUTORIZADO), sesion=sesion), db, motor)


def _esperar(cond, segundos=3):
    fin = time.time() + segundos
    while time.time() < fin and not cond():
        time.sleep(0.01)
    return cond()


# ---- 1. el polling no muere por errores de red ----
def test_hilo_de_polling_sobrevive_a_dos_errores_de_conexion(db, motor, caplog):
    sesion = SesionFalsa(updates=[{**msg("/estado"), "update_id": 5}], errores_get=2)
    bot = Bot(Telegram("T", str(AUTORIZADO), sesion=sesion), db, motor,
              esperas=(0.01, 0.01, 0.01, 0.01))
    detener = threading.Event()
    hilo = threading.Thread(target=bot.correr, args=(detener,), daemon=True)
    with caplog.at_level(logging.WARNING, logger="bot"):
        hilo.start()
        # tras los dos errores seguidos el hilo se recupera y atiende el comando
        assert _esperar(lambda: len(sesion.de("sendMessage")) == 1)
        assert hilo.is_alive()
        detener.set()
        hilo.join(timeout=2)
    assert not hilo.is_alive()                 # y termina limpio si se le pide
    avisos = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(avisos) == 2


class DetenerFalso:
    """Event falso: registra cada espera y se detiene tras N."""

    def __init__(self, max_esperas):
        self.esperas, self.max = [], max_esperas

    def is_set(self):
        return len(self.esperas) >= self.max

    def wait(self, t):
        self.esperas.append(t)


def test_espera_creciente_5_10_20_30_y_se_mantiene_en_30(db, motor):
    bot = Bot(Telegram("T", str(AUTORIZADO), sesion=SesionFalsa(fallar=True)), db, motor)
    detener = DetenerFalso(6)
    bot.correr(detener)
    assert detener.esperas == [5, 10, 20, 30, 30, 30]


def test_espera_se_reinicia_tras_un_exito(db, motor):
    bot = Bot(Telegram("T", str(AUTORIZADO), sesion=SesionFalsa()), db, motor)
    resultados = iter([False, False, True, False])
    bot.sondear_una_vez = lambda *a, **k: next(resultados)
    detener = DetenerFalso(3)
    bot.correr(detener)
    assert detener.esperas == [5, 10, 5]   # el éxito intermedio reinicia la espera


def test_excepcion_inesperada_en_el_sondeo_no_mata_el_hilo(db, motor):
    bot = Bot(Telegram("T", str(AUTORIZADO), sesion=SesionFalsa()), db, motor)
    llamadas = []

    def roto(*a, **k):
        llamadas.append(1)
        raise RuntimeError("bug")
    bot.sondear_una_vez = roto
    detener = DetenerFalso(3)
    bot.correr(detener)
    assert len(llamadas) == 3 and detener.esperas == [5, 10, 20]


# ---- 2. "message is not modified" no es un error ----
NO_MODIFICADO = ('{"ok":false,"error_code":400,"description":'
                 '"Bad Request: message is not modified: specified new message '
                 'content and reply markup are exactly the same"}')


def test_message_is_not_modified_se_ignora_en_silencio(caplog):
    s = SesionFalsa(respuestas={"editMessageReplyMarkup": (400, NO_MODIFICADO)})
    tg = Telegram("T", str(AUTORIZADO), sesion=s)
    with caplog.at_level(logging.DEBUG):
        assert tg.quitar_botones(AUTORIZADO, 77) == BOTON_AUSENTE
    assert caplog.records == []


def test_otro_error_400_al_quitar_botones_si_se_registra(caplog):
    s = SesionFalsa(respuestas={"editMessageReplyMarkup": (
        400, '{"description":"Bad Request: message to edit not found"}')})
    tg = Telegram("T", str(AUTORIZADO), sesion=s)
    assert tg.quitar_botones(AUTORIZADO, 77) == BOTON_ERROR
    assert any(r.levelno == logging.ERROR for r in caplog.records)


def test_quitar_botones_ok(sesion):
    tg = Telegram("T", str(AUTORIZADO), sesion=sesion)
    assert tg.quitar_botones(AUTORIZADO, 77) == BOTON_QUITADO
    assert sesion.de("editMessageReplyMarkup")[0]["reply_markup"] == {"inline_keyboard": []}


def test_boton_que_ya_no_existe_responde_ya_registrado_sin_errores(bot, sesion, db, caplog):
    sesion.respuestas["editMessageReplyMarkup"] = (400, NO_MODIFICADO)
    bot.procesar_update(boton(1))
    assert db.contar("vaciados") == 0
    assert sesion.de("answerCallbackQuery")[0]["text"] == "Ya registrado ✅"
    assert sesion.de("editMessageText") == []
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


# ---- 3. sin vaciados duplicados + columna origen ----
def test_segundo_clic_en_5_min_responde_ya_registrado(bot, db, sesion, reloj):
    bot.procesar_update(boton(1))
    reloj.avanzar(minutes=4, seconds=59)
    bot.procesar_update(boton(1))
    assert db.contar("vaciados") == 1
    respuestas = [d["text"] for d in sesion.de("answerCallbackQuery")]
    assert "Ya registrado" in respuestas[1] and "Ya registrado" not in respuestas[0]
    assert len(sesion.de("editMessageText")) == 1   # el texto se cambia solo la primera vez


def test_pasados_5_min_se_puede_registrar_otro(bot, db, reloj):
    bot.procesar_update(boton(1))
    reloj.avanzar(minutes=5)
    bot.procesar_update(boton(1))
    assert db.contar("vaciados") == 2


def test_la_ventana_es_por_basurero(bot, db):
    bot.procesar_update(boton(1))
    bot.procesar_update(boton(2))
    assert db.contar("vaciados") == 2


def test_origen_manual_al_usar_el_boton(bot, db):
    bot.procesar_update(boton(1))
    assert db._ejecutar("SELECT origen, chat_id FROM vaciados") == [("manual", AUTORIZADO)]


def test_origen_automatico_al_detectar_caida(motor, db, b1):
    motor.procesar_lectura(b1, lectura(95))
    motor.procesar_lectura(b1, lectura(10))
    assert db._ejecutar("SELECT origen, chat_id FROM vaciados") == [("automatico", None)]


def test_boton_tras_vaciado_automatico_reciente_no_duplica(bot, motor, db, b1, sesion):
    motor.procesar_lectura(b1, lectura(95))
    motor.procesar_lectura(b1, lectura(10))     # vaciado automático
    bot.procesar_update(boton(1))
    assert db.contar("vaciados") == 1
    assert "Ya registrado" in sesion.de("answerCallbackQuery")[0]["text"]


def test_registrar_vaciado_rechaza_origen_invalido(db):
    with pytest.raises(ValueError):
        db.registrar_vaciado(1, "2026-11-28T00:00:00Z", origen="otro")


def test_migracion_origen_marca_manuales_los_que_tienen_chat_id(tmp_path):
    ruta = str(tmp_path / "vieja2.db")
    con = sqlite3.connect(ruta)
    con.execute("CREATE TABLE vaciados(id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " basurero_id INTEGER NOT NULL, ts TEXT NOT NULL, chat_id INTEGER)")
    con.execute("INSERT INTO vaciados(basurero_id, ts, chat_id) VALUES (1,'a',123)")
    con.execute("INSERT INTO vaciados(basurero_id, ts, chat_id) VALUES (1,'b',NULL)")
    con.commit()
    con.close()
    d = BaseDatos(ruta)
    assert d._ejecutar("SELECT origen FROM vaciados ORDER BY id") == [("manual",), ("automatico",)]


# ---- orden de las acciones al pulsar "Recolectado" ----
def test_orden_quitar_boton_responder_registrar_editar_texto(bot, sesion, db):
    bot.procesar_update(boton(1))
    assert [m for m, _ in sesion.llamadas] == [
        "editMessageReplyMarkup", "answerCallbackQuery", "editMessageText"]
    assert sesion.de("editMessageText")[0]["text"] == "Vaciado registrado por Ana a las 06:00"
    assert sesion.de("answerCallbackQuery")[0]["text"] == "Recolección registrada ✅"
    assert db.contar("vaciados") == 1


def test_pulsacion_repetida_no_inserta_ni_edita_otra_vez(bot, sesion, db):
    bot.procesar_update(boton(1))
    # Telegram ya no tiene botón que quitar: el 2º clic recibe "not modified"
    sesion.respuestas["editMessageReplyMarkup"] = (400, NO_MODIFICADO)
    bot.procesar_update(boton(1))
    bot.procesar_update(boton(1))
    assert db.contar("vaciados") == 1
    textos = [d["text"] for d in sesion.de("answerCallbackQuery")]
    assert textos == ["Recolección registrada ✅", "Ya registrado ✅", "Ya registrado ✅"]
    assert len(sesion.de("editMessageText")) == 1


def test_pulsacion_repetida_con_boton_viejo_dentro_de_5_min(bot, sesion, db, reloj):
    """El botón sigue en pantalla (p. ej. otra alerta roja) pero hay vaciado reciente."""
    bot.procesar_update(boton(1))
    reloj.avanzar(minutes=2)
    bot.procesar_update(boton(1))
    assert db.contar("vaciados") == 1
    assert sesion.de("answerCallbackQuery")[1]["text"] == "Ya registrado ✅"
    assert len(sesion.de("editMessageText")) == 1


# ---- 1. "query is too old" no es ERROR ----
TOO_OLD = ('{"ok":false,"error_code":400,"description":"Bad Request: query is too '
           'old and response timeout expired or query ID is invalid"}')


def test_query_too_old_es_warning_y_no_frena_el_registro(bot, sesion, db, caplog):
    sesion.respuestas["answerCallbackQuery"] = (400, TOO_OLD)
    with caplog.at_level(logging.DEBUG):
        bot.procesar_update(boton(1))          # no debe lanzar
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert [r for r in caplog.records if r.levelno == logging.WARNING
            and "query is too old" in r.getMessage()]
    # la pulsación se siguió procesando
    assert db.contar("vaciados") == 1
    assert len(sesion.de("editMessageText")) == 1


def test_responder_callback_too_old_devuelve_false_sin_error(sesion, caplog):
    sesion.respuestas["answerCallbackQuery"] = (400, TOO_OLD)
    tg = Telegram("T", str(AUTORIZADO), sesion=sesion)
    assert tg.responder_callback("cb1", "hola") is False
    assert [r.levelno for r in caplog.records] == [logging.WARNING]


def test_otro_400_en_answer_callback_si_es_error(sesion, caplog):
    sesion.respuestas["answerCallbackQuery"] = (400, '{"description":"Bad Request: otra cosa"}')
    Telegram("T", str(AUTORIZADO), sesion=sesion).responder_callback("cb1", "hola")
    assert [r.levelno for r in caplog.records] == [logging.ERROR]


# ---- 3. ventana de 5 min también en la detección automática ----
def _ciclo_de_vaciado(motor, b1):
    motor.procesar_lectura(b1, lectura(95))
    motor.procesar_lectura(b1, lectura(10))   # caída > 40: vaciado


def test_vaciado_automatico_dentro_de_5_min_no_se_duplica(motor, db, b1, reloj):
    _ciclo_de_vaciado(motor, b1)
    reloj.avanzar(minutes=2)
    _ciclo_de_vaciado(motor, b1)              # otro "vaciado" a los 2 min
    assert db.contar("vaciados") == 1


def test_vaciado_automatico_pasados_5_min_si_se_registra(motor, db, b1, reloj):
    _ciclo_de_vaciado(motor, b1)
    reloj.avanzar(minutes=5)
    _ciclo_de_vaciado(motor, b1)
    assert db.contar("vaciados") == 2


def test_vaciado_automatico_omitido_igual_reinicia_los_avisos(motor, notif, b1, reloj):
    _ciclo_de_vaciado(motor, b1)              # rojo + vaciado
    reloj.avanzar(minutes=1)
    motor.procesar_lectura(b1, lectura(95))   # rojo repetido: aún no pasan 60 min
    # (el nivel bajó a 10 antes, así que verde reinició; vuelve a avisar)
    assert notif.tipos() == ["rojo", "rojo"]
    motor.procesar_lectura(b1, lectura(10))   # vaciado omitido por la ventana
    reloj.avanzar(minutes=1)
    motor.procesar_lectura(b1, lectura(95))
    assert notif.tipos() == ["rojo", "rojo", "rojo"]


def test_ventana_de_vaciado_automatico_es_por_basurero(motor, db, reloj):
    for bid in (1, 2):
        b = db.obtener_basurero(bid)
        motor.procesar_lectura(b, lectura(95, bid))
        motor.procesar_lectura(b, lectura(10, bid))
    assert db.contar("vaciados") == 2


def test_vaciado_automatico_tras_manual_reciente_no_se_duplica(motor, db, b1, reloj):
    motor.procesar_lectura(b1, lectura(95))
    motor.registrar_recoleccion(b1, AUTORIZADO)   # manual
    reloj.avanzar(minutes=1)
    motor.procesar_lectura(b1, lectura(95))
    motor.procesar_lectura(b1, lectura(10))       # auto, dentro de la ventana
    assert db._ejecutar("SELECT origen FROM vaciados") == [("manual",)]
