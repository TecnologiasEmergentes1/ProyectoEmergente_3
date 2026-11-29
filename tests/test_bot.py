"""Pruebas del bot de Telegram con una sesión HTTP falsa (sin red)."""
import sqlite3

import pytest

from backend.bot import Bot
from backend.db import BaseDatos
from backend.telegram import Telegram
from tests.conftest import lectura

AUTORIZADO, EXTRAÑO = 111, 999


class SesionFalsa:
    """Registra las llamadas a la Bot API y devuelve respuestas predefinidas."""

    def __init__(self, updates=None, fallar=False):
        self.llamadas = []
        self.updates = updates or []
        self.fallar = fallar

    def post(self, url, json=None, timeout=None):
        if self.fallar:
            raise ConnectionError("sin red")
        metodo = url.rsplit("/", 1)[1]
        self.llamadas.append((metodo, json))
        resultado = self.updates if metodo == "getUpdates" else True

        class R:
            status_code, text = 200, ""

            def json(_):
                return {"ok": True, "result": resultado}
        return R()

    def de(self, metodo):
        return [d for m, d in self.llamadas if m == metodo]


@pytest.fixture
def sesion():
    return SesionFalsa()


@pytest.fixture
def tg(sesion):
    return Telegram("TOKEN", f"{AUTORIZADO}", sesion=sesion)


@pytest.fixture
def bot(tg, db, motor):
    return Bot(tg, db, motor)


def msg(texto, chat=AUTORIZADO):
    return {"update_id": 1, "message": {"chat": {"id": chat}, "text": texto}}


def boton(bid=1, chat=AUTORIZADO, data=None):
    return {"update_id": 2, "callback_query": {
        "id": "cb1", "from": {"id": 5, "first_name": "Ana"},
        "data": data or f"recolectado:{bid}",
        "message": {"message_id": 77, "chat": {"id": chat}}}}


# ---- alerta roja con botón ----
def test_alerta_roja_lleva_boton_recolectado(tg, sesion, b1):
    tg.enviar_alerta(b1, "rojo", 95.0, "2026-11-28T23:40:00Z")
    enviado = sesion.de("sendMessage")[0]
    boton_ = enviado["reply_markup"]["inline_keyboard"][0][0]
    assert boton_["callback_data"] == "recolectado:1"
    assert "Recolectado" in boton_["text"]


@pytest.mark.parametrize("tipo", ["amarillo", "sin_comunicacion", "sensor_falla"])
def test_otras_alertas_no_llevan_boton(tg, sesion, b1, tipo):
    tg.enviar_alerta(b1, tipo, 75.0, "2026-11-28T23:40:00Z")
    assert "reply_markup" not in sesion.de("sendMessage")[0]


def test_alertas_van_a_todos_los_chats_autorizados(sesion, b1):
    tg = Telegram("T", "111, -222", sesion=sesion)
    tg.enviar_alerta(b1, "amarillo", 75.0, "2026-11-28T23:40:00Z")
    assert [d["chat_id"] for d in sesion.de("sendMessage")] == ["111", "-222"]
    assert len(sesion.de("sendLocation")) == 2


# ---- botón Recolectado ----
def test_boton_registra_vaciado_con_chat_id(bot, db, sesion):
    bot.procesar_update(boton(1))
    fila = db._ejecutar("SELECT basurero_id, chat_id FROM vaciados")
    assert fila == [(1, AUTORIZADO)]
    assert sesion.de("answerCallbackQuery")[0]["callback_query_id"] == "cb1"
    assert sesion.de("editMessageReplyMarkup")[0]["message_id"] == 77
    edicion = sesion.de("editMessageText")[0]
    assert edicion["chat_id"] == AUTORIZADO and edicion["message_id"] == 77
    assert edicion["text"] == "Vaciado registrado por Ana a las 06:00"  # 12:00 UTC
    assert "reply_markup" not in edicion


def test_boton_reinicia_estado_de_alertas(bot, motor, notif, b1, reloj):
    motor.procesar_lectura(b1, lectura(95))
    reloj.avanzar(minutes=5)
    motor.procesar_lectura(b1, lectura(96))
    assert notif.tipos() == ["rojo"]            # todavía dentro de los 60 min
    bot.procesar_update(boton(1))
    reloj.avanzar(minutes=1)
    motor.procesar_lectura(b1, lectura(97))     # sigue lleno: alerta de inmediato
    assert notif.tipos() == ["rojo", "rojo"]


def test_lectura_vacia_tras_boton_no_duplica_vaciado(bot, motor, b1, db):
    motor.procesar_lectura(b1, lectura(95))
    bot.procesar_update(boton(1))
    motor.procesar_lectura(b1, lectura(5))      # ya vacío
    assert db.contar("vaciados") == 1


def test_boton_de_basurero_desconocido(bot, db, sesion):
    bot.procesar_update(boton(99))
    assert db.contar("vaciados") == 0
    assert "desconocido" in sesion.de("answerCallbackQuery")[0]["text"].lower()


def test_boton_con_datos_basura_se_ignora(bot, db, sesion):
    bot.procesar_update(boton(data="recolectado:abc"))
    bot.procesar_update(boton(data="otra_cosa"))
    assert db.contar("vaciados") == 0 and sesion.llamadas == []


# ---- autorización ----
def test_chat_no_autorizado_no_recibe_respuesta(bot, db, sesion):
    bot.procesar_update(msg("/estado", chat=EXTRAÑO))
    bot.procesar_update(msg("/criticos", chat=EXTRAÑO))
    bot.procesar_update(boton(1, chat=EXTRAÑO))
    assert sesion.llamadas == []
    assert db.contar("vaciados") == 0


# ---- comandos ----
def test_estado_lista_cada_basurero(bot, db, sesion):
    db.guardar_lectura(1, 95.0, 5.0, 3.9, "2026-11-28T23:40:00Z")
    db.guardar_lectura(2, 75.0, 30.0, 3.9, "2026-11-28T23:40:00Z")
    bot.procesar_update(msg("/estado"))
    texto = sesion.de("sendMessage")[0]["text"]
    assert "95.0% - ROJO" in texto and "75.0% - AMARILLO" in texto
    assert "#3): sin lecturas" in texto
    assert sesion.de("sendMessage")[0]["chat_id"] == AUTORIZADO


def test_estado_usa_la_ultima_lectura(bot, db, sesion):
    db.guardar_lectura(1, 95.0, 5.0, 3.9, "2026-11-28T10:00:00Z")
    db.guardar_lectura(1, 20.0, 80.0, 3.9, "2026-11-28T11:00:00Z")
    bot.procesar_update(msg("/estado"))
    assert "20.0% - VERDE" in sesion.de("sendMessage")[0]["text"]


def test_criticos_solo_rojos_de_mayor_a_menor(bot, db, sesion):
    db.guardar_lectura(1, 91.0, 9.0, 3.9, "2026-11-28T23:40:00Z")
    db.guardar_lectura(2, 99.0, 1.0, 3.9, "2026-11-28T23:40:00Z")
    db.guardar_lectura(3, 75.0, 20.0, 3.9, "2026-11-28T23:40:00Z")
    bot.procesar_update(msg("/criticos"))
    texto = sesion.de("sendMessage")[0]["text"]
    assert texto.index("#2") < texto.index("#1") and "#3" not in texto


def test_criticos_sin_rojos(bot, sesion):
    bot.procesar_update(msg("/criticos"))
    assert "No hay basureros en rojo" in sesion.de("sendMessage")[0]["text"]


def test_comando_con_nombre_del_bot_y_texto_normal(bot, sesion):
    bot.procesar_update(msg("/estado@CiudadLimpiaBot"))
    bot.procesar_update(msg("hola"))
    bot.procesar_update(msg("/desconocido"))
    assert len(sesion.de("sendMessage")) == 1


# ---- long polling ----
def test_sondeo_procesa_updates_y_avanza_offset(tg, sesion, db, motor):
    sesion.updates = [{**msg("/estado"), "update_id": 10}]
    bot = Bot(tg, db, motor)
    assert bot.sondear_una_vez(espera_s=0)
    assert len(sesion.de("sendMessage")) == 1
    sesion.updates = []
    bot.sondear_una_vez(espera_s=0)
    assert sesion.de("getUpdates")[1]["offset"] == 11


def test_sondeo_con_error_de_red_devuelve_false(db, motor):
    bot = Bot(Telegram("T", "111", sesion=SesionFalsa(fallar=True)), db, motor)
    assert bot.sondear_una_vez(espera_s=0) is False


def test_update_que_falla_no_detiene_el_sondeo(tg, sesion, db, motor):
    sesion.updates = [{"update_id": 1, "callback_query": {"id": "x"}},  # sin 'message'
                      {**msg("/estado"), "update_id": 2}]
    bot = Bot(tg, db, motor)
    assert bot.sondear_una_vez(espera_s=0)
    assert len(sesion.de("sendMessage")) == 1


# ---- migración de la BD ----
def test_migracion_agrega_chat_id_a_vaciados(tmp_path):
    ruta = str(tmp_path / "vieja.db")
    con = sqlite3.connect(ruta)
    con.execute("CREATE TABLE vaciados(id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " basurero_id INTEGER NOT NULL, ts TEXT NOT NULL)")
    con.commit()
    con.close()
    d = BaseDatos(ruta)
    d.registrar_vaciado(1, "2026-11-28T00:00:00Z", 123)
    assert d._ejecutar("SELECT chat_id FROM vaciados") == [(123,)]
