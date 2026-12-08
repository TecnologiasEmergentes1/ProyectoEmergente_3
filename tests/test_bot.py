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
        "data": data or f"enviar:{bid}",
        "message": {"message_id": 77, "chat": {"id": chat},
                    "text": "ALERTA\nNivel: 95.0%"}}}


# ---- botones de las alertas ----
@pytest.mark.parametrize("tipo", ["amarillo", "rojo"])
def test_alertas_amarilla_y_roja_llevan_enviar_a_recolectar(tg, sesion, b1, tipo):
    tg.enviar_alerta(b1, tipo, 95.0, "2026-11-28T23:40:00Z")
    boton_ = sesion.de("sendMessage")[0]["reply_markup"]["inline_keyboard"][0][0]
    assert boton_ == {"text": "🚛 Enviar a recolectar", "callback_data": "enviar:1"}


def test_alerta_de_falla_lleva_confirmacion_manual(tg, sesion, b1):
    tg.enviar_alerta(b1, "sensor_falla", None, "2026-11-28T23:40:00Z")
    boton_ = sesion.de("sendMessage")[0]["reply_markup"]["inline_keyboard"][0][0]
    assert boton_ == {"text": "Confirmar vaciado manual", "callback_data": "manual:1"}


def test_sin_comunicacion_no_lleva_boton(tg, sesion, b1):
    tg.enviar_alerta(b1, "sin_comunicacion", 75.0, "2026-11-28T23:40:00Z")
    assert "reply_markup" not in sesion.de("sendMessage")[0]


def test_alertas_van_a_todos_los_chats_autorizados(sesion, b1):
    tg = Telegram("T", "111, -222", sesion=sesion)
    tg.enviar_alerta(b1, "amarillo", 75.0, "2026-11-28T23:40:00Z")
    assert [d["chat_id"] for d in sesion.de("sendMessage")] == ["111", "-222"]
    assert len(sesion.de("sendLocation")) == 2


def test_boton_de_basurero_desconocido(bot, db, sesion):
    bot.procesar_update(boton(99))
    assert db.contar("asignaciones") == 0
    assert "desconocido" in sesion.de("answerCallbackQuery")[0]["text"].lower()


def test_boton_con_datos_basura_se_ignora(bot, db, sesion):
    bot.procesar_update(boton(data="enviar:abc"))
    bot.procesar_update(boton(data="otra_cosa"))
    assert db.contar("asignaciones") == 0
    # solo se contesta la pulsación, sin texto
    assert [(m, d["text"]) for m, d in sesion.llamadas] == [
        ("answerCallbackQuery", "")] * 2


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
