"""Comando /ruta: propuesta, aprobación/rechazo y errores. Sin red."""
import json
import logging

import pytest

from backend import agente
from backend.bot import COMANDOS, ERROR_RUTA, SIN_RUTA
from backend.db import BaseDatos
from tests.test_recoleccion import (ALERTAS, CUADRILLA, asignaciones, boton,
                                    leer_nivel, msg)
from tests.test_recoleccion import bot, publicados, sesion, tg  # noqa: F401 (fixtures)


def basurero(bid, nivel, minutos=0, pendiente=False):
    return {"id": bid, "nombre": f"B{bid}", "lat": 14.0, "lon": -87.0,
            "nivel_pct": nivel, "bateria_v": 3.9, "minutos_en_rojo": minutos,
            "pendiente": pendiente}


# ---- agente.proponer_ruta ----
def test_solo_amarillos_y_rojos_sin_pendiente():
    r = agente.proponer_ruta([
        basurero(1, 69.9), basurero(2, 70), basurero(3, 95, pendiente=True),
        basurero(4, None), basurero(5, 90)])
    assert r["orden"] == [5, 2]
    assert "en rojo: 1, en amarillo: 1" in r["resumen"]


def test_ordena_por_nivel_y_desempata_por_minutos_en_rojo():
    r = agente.proponer_ruta([
        basurero(1, 95, minutos=5), basurero(2, 100, minutos=1),
        basurero(3, 95, minutos=40), basurero(4, 80)])
    assert r["orden"] == [2, 3, 1, 4]


def test_sin_candidatos_devuelve_orden_vacio():
    assert agente.proponer_ruta([basurero(1, 20)])["orden"] == []


# ---- /ruta ----
@pytest.fixture
def llenos(motor, db):
    leer_nivel(motor, db, 92, 1)
    leer_nivel(motor, db, 99, 2)
    leer_nivel(motor, db, 30, 3)


def pedir_ruta(bot, sesion):
    sesion.llamadas.clear()
    bot.procesar_update(msg("/ruta"))
    return sesion.de("sendMessage")[-1]


def propuesta_enviada(bot, sesion):
    return pedir_ruta(bot, sesion)["text"]


def decidir(bot, sesion, accion="aprobar", ruta_id=1, quien="Sofi", texto=None):
    if texto is None:
        texto = sesion.de("sendMessage")[-1]["text"]
    sesion.llamadas.clear()
    bot.procesar_update(boton(accion, ruta_id, quien=quien, texto=texto))


def rutas(db):
    return db._ejecutar(
        "SELECT orden_json, estado, chat_id, decidido_por, ts_decision FROM rutas")


@pytest.mark.usefixtures("llenos")
def test_ruta_muestra_la_propuesta_con_botones(bot, sesion, db):
    enviado = pedir_ruta(bot, sesion)
    texto = enviado["text"]
    assert texto.index("1. UNAH") < texto.index("2. Parque Central")
    assert "Nivel: 99.0%" in texto and "Ubicación: 14.08200, -87.19000" in texto
    assert "Paradas: 2" in texto and "La Leona" not in texto
    [fila] = enviado["reply_markup"]["inline_keyboard"]
    assert [(b["text"], b["callback_data"]) for b in fila] == [
        ("✅ Aprobar y enviar", "aprobar:1"), ("❌ Rechazar", "rechazar:1")]


@pytest.mark.usefixtures("llenos")
def test_pedir_la_ruta_no_envia_nada(bot, sesion, db, publicados):
    pedir_ruta(bot, sesion)
    assert [m for m, _ in sesion.llamadas] == ["sendMessage"]
    assert publicados == [] and db.contar("asignaciones") == 0
    assert rutas(db) == [("[2, 1]", "pendiente", ALERTAS, None, None)]


@pytest.mark.usefixtures("llenos")
def test_aprobar_asigna_publica_y_avisa_en_orden(bot, sesion, db, publicados, reloj):
    pedir_ruta(bot, sesion)
    reloj.avanzar(minutes=2)
    decidir(bot, sesion)
    assert [(a[0], a[1], a[3]) for a in asignaciones(db)] == [
        (2, "Sofi", "pendiente"), (1, "Sofi", "pendiente")]
    assert [(t.split("/")[2], p["id"], r) for t, p, r in publicados] == [
        ("2", 2, True), ("1", 1, True)]
    avisos = sesion.de("sendMessage")
    assert [d["chat_id"] for d in avisos] == [str(CUADRILLA)] * 2
    assert "parada 1 de 2" in avisos[0]["text"] and "UNAH" in avisos[0]["text"]
    assert "parada 2 de 2" in avisos[1]["text"] and "Central" in avisos[1]["text"]
    assert len(sesion.de("sendLocation")) == 2
    assert rutas(db) == [("[2, 1]", "aprobada", ALERTAS, "Sofi", reloj().isoformat())]


@pytest.mark.usefixtures("llenos")
def test_aprobar_edita_el_mensaje_y_quita_los_botones(bot, sesion):
    original = propuesta_enviada(bot, sesion)
    decidir(bot, sesion)
    [edicion] = sesion.de("editMessageText")
    assert edicion["text"].startswith(original)
    assert "✅ Aprobada por Sofi a las 06:00" in edicion["text"]
    assert "Enviados: 1. UNAH" in edicion["text"]
    assert "reply_markup" not in edicion


@pytest.mark.usefixtures("llenos")
def test_aprobar_responde_la_pulsacion_primero(bot, sesion, motor, db):
    pedir_ruta(bot, sesion)
    eventos = []
    motor.publicar = lambda *a: eventos.append("mqtt")
    post = sesion.post

    def post_anotado(url, json=None, timeout=None):
        eventos.append(url.rsplit("/", 1)[1])
        return post(url, json=json, timeout=timeout)
    sesion.post = post_anotado
    decidir(bot, sesion)
    assert eventos[:4] == ["answerCallbackQuery", "mqtt", "mqtt", "editMessageText"]


@pytest.mark.usefixtures("llenos")
def test_aprobar_salta_los_que_ya_tienen_asignacion(bot, sesion, db, publicados):
    original = propuesta_enviada(bot, sesion)
    bot.procesar_update(boton(bid=2))          # alguien lo envía antes de aprobar
    publicados.clear()
    decidir(bot, sesion, texto=original)
    assert db.contar("asignaciones") == 2
    assert [p["id"] for _, p, _ in publicados] == [1]
    [aviso] = sesion.de("sendMessage")
    assert "parada 1 de 1" in aviso["text"]
    assert "Omitido: UNAH" in sesion.textos("editMessageText")[0]


@pytest.mark.usefixtures("llenos")
def test_aprobar_salta_los_que_ya_se_vaciaron(bot, sesion, db, motor):
    original = propuesta_enviada(bot, sesion)
    leer_nivel(motor, db, 4, 2)
    decidir(bot, sesion, texto=original)
    assert [a[0] for a in asignaciones(db)] == [1]
    assert "ya está en 4 %" in sesion.textos("editMessageText")[0]


@pytest.mark.usefixtures("llenos")
def test_rechazar_no_envia_nada(bot, sesion, db, publicados):
    pedir_ruta(bot, sesion)
    decidir(bot, sesion, "rechazar")
    assert db.contar("asignaciones") == 0 and publicados == []
    assert [m for m, _ in sesion.llamadas] == ["answerCallbackQuery", "editMessageText"]
    assert "❌ Rechazada por Sofi" in sesion.textos("editMessageText")[0]
    assert rutas(db)[0][1] == "rechazada"


@pytest.mark.usefixtures("llenos")
@pytest.mark.parametrize("primera, segunda", [
    ("aprobar", "aprobar"), ("aprobar", "rechazar"), ("rechazar", "aprobar")])
def test_una_ruta_decidida_no_se_decide_otra_vez(bot, sesion, db, publicados,
                                                 primera, segunda):
    original = propuesta_enviada(bot, sesion)
    decidir(bot, sesion, primera, texto=original)
    antes = (rutas(db), asignaciones(db), len(publicados))
    decidir(bot, sesion, segunda, quien="Otro", texto=original)
    assert (rutas(db), asignaciones(db), len(publicados)) == antes
    assert "ya fue" in sesion.textos("answerCallbackQuery")[0]
    assert "por Sofi" in sesion.textos("answerCallbackQuery")[0]
    assert [m for m, _ in sesion.llamadas] == [
        "answerCallbackQuery", "editMessageReplyMarkup"]


def test_ruta_desconocida(bot, sesion, db):
    decidir(bot, sesion, ruta_id=77, texto="x")
    assert sesion.textos("answerCallbackQuery") == ["Ruta desconocida"]
    assert db.contar("asignaciones") == 0


@pytest.mark.usefixtures("llenos")
@pytest.mark.parametrize("accion", ["aprobar", "rechazar"])
def test_la_cuadrilla_no_puede_decidir_rutas(bot, sesion, db, publicados, accion):
    pedir_ruta(bot, sesion)
    antes = rutas(db)
    sesion.llamadas.clear()
    bot.procesar_update(boton(accion, 1, chat=CUADRILLA))
    # solo la respuesta: no se edita el mensaje ni se quitan los botones
    assert [(m, d["text"]) for m, d in sesion.llamadas] == [
        ("answerCallbackQuery", "Solo el supervisor puede aprobar rutas")]
    assert rutas(db) == antes and publicados == []
    assert db.contar("asignaciones") == 0
    bot.procesar_update(boton("aprobar", 1))     # el supervisor todavía puede
    assert rutas(db)[0][1] == "aprobada"


@pytest.mark.usefixtures("llenos")
def test_chat_extraño_no_puede_aprobar(bot, sesion, db):
    pedir_ruta(bot, sesion)
    bot.procesar_update(boton("aprobar", 1, chat=999))
    assert rutas(db)[0][1] == "pendiente" and db.contar("asignaciones") == 0


def test_sin_basureros_que_recoger(bot, sesion, db, motor):
    leer_nivel(motor, db, 30)
    enviado = pedir_ruta(bot, sesion)
    assert enviado["text"] == SIN_RUTA and "reply_markup" not in enviado
    assert db.contar("rutas") == 0


def test_minutos_en_rojo_cuentan_desde_el_inicio_de_la_racha(bot, db, reloj):
    for nivel, hora in ((95, "10:00"), (50, "11:00"), (91, "11:20"), (96, "11:50")):
        db.guardar_lectura(1, nivel, 100 - nivel, 3.7, f"2026-11-28T{hora}:00Z")
    db.guardar_lectura(2, 80, 20, 3.9, "2026-11-28T11:00:00Z")
    d1, d2, d3, *_ = bot._datos_para_ruta()
    assert (d1["nivel_pct"], d1["bateria_v"], d1["minutos_en_rojo"]) == (96, 3.7, 40)
    assert d2["minutos_en_rojo"] == 0 and not d2["pendiente"]
    assert (d3["nivel_pct"], d3["bateria_v"]) == (None, None)


# ---- errores de proponer_ruta ----
@pytest.mark.usefixtures("llenos")
def test_excepcion_en_proponer_ruta(bot, sesion, db, monkeypatch, caplog):
    def roto(_):
        raise TimeoutError("el modelo no respondió")
    monkeypatch.setattr(agente, "proponer_ruta", roto)
    assert propuesta_enviada(bot, sesion) == ERROR_RUTA
    assert [r for r in caplog.records if r.levelno == logging.ERROR]
    assert db.contar("rutas") == 0
    bot.procesar_update(msg("/estado"))          # el bot sigue vivo
    assert "Estado de los basureros" in sesion.textos()[-1]


@pytest.mark.usefixtures("llenos")
@pytest.mark.parametrize("respuesta", [
    None, {}, {"orden": [1]}, {"orden": "1,2", "resumen": "x"},
    {"orden": [99], "resumen": "x"}, {"orden": [1, 1], "resumen": "x"},
    {"orden": ["1"], "resumen": "x"}, {"orden": [1], "resumen": None},
])
def test_respuesta_mal_formada_se_trata_como_error(bot, sesion, db, monkeypatch,
                                                   caplog, respuesta):
    monkeypatch.setattr(agente, "proponer_ruta", lambda _: respuesta)
    assert propuesta_enviada(bot, sesion) == ERROR_RUTA
    assert db.contar("rutas") == 0
    assert [r for r in caplog.records if r.levelno == logging.ERROR]


@pytest.mark.usefixtures("llenos")
def test_resumen_largo_se_recorta(bot, sesion, monkeypatch):
    monkeypatch.setattr(agente, "proponer_ruta",
                        lambda _: {"orden": [1], "resumen": "a" * 9000})
    assert len(propuesta_enviada(bot, sesion)) < 1300


# ---- comandos y migración ----
def test_ruta_esta_en_los_comandos_y_la_ayuda(bot):
    assert "ruta" in [c for c, _ in COMANDOS] and "/ruta" in bot.texto_ayuda()


def test_la_tabla_rutas_se_agrega_a_una_base_existente(tmp_path):
    ruta = str(tmp_path / "anterior.db")
    d = BaseDatos(ruta)
    d.sembrar()
    d.registrar_vaciado(1, "2026-11-01T00:00:00+00:00")
    d._ejecutar("DROP TABLE rutas", commit=True)     # como antes de /ruta
    d2 = BaseDatos(ruta)
    assert d2.contar("vaciados") == 1 and d2.contar("rutas") == 0
    rid = d2.crear_ruta("2026-11-28T00:00:00+00:00", [2, 1], "r", 111)
    assert json.loads(d2.obtener_ruta(rid).orden_json) == [2, 1]
