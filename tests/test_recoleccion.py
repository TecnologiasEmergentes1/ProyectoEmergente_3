"""Flujo "Enviar a recolectar" -> confirmación por el sensor. Sin red."""
import json
import logging
import random
import sqlite3
from datetime import timedelta

import pytest

from backend.alertas import MotorAlertas
from backend.bot import COMANDOS, Bot
from backend.db import BaseDatos
from backend.telegram import Telegram
from simulador.simulador import Simulacion
from tests.conftest import lectura

ALERTAS, CUADRILLA, EXTRAÑO = 111, -222, 999
TEXTO_ALERTA = ("🔴 ALERTA: basurero lleno\nNivel: 92.0%\nHora: 06:00\n"
                "Ubicación: 14.10180, -87.20650")


class SesionFalsa:
    def __init__(self):
        self.llamadas = []

    def post(self, url, json=None, timeout=None):
        self.llamadas.append((url.rsplit("/", 1)[1], json))

        class R:
            status_code, text = 200, ""

            def json(_):
                return {"ok": True, "result": True}
        return R()

    def de(self, metodo):
        return [d for m, d in self.llamadas if m == metodo]

    def textos(self, metodo="sendMessage"):
        return [d["text"] for d in self.de(metodo)]


@pytest.fixture
def sesion():
    return SesionFalsa()


@pytest.fixture
def tg(sesion):
    return Telegram("T", str(ALERTAS), sesion=sesion,
                    cuadrilla_chat_id=str(CUADRILLA))


@pytest.fixture
def publicados(motor):
    """(tópico, JSON o None si va vacío, retain) de cada publicación MQTT."""
    salida = []
    motor.publicar = lambda t, p, r: salida.append((t, json.loads(p) if p else None, r))
    return salida


@pytest.fixture
def bot(tg, db, motor, publicados):
    return Bot(tg, db, motor)


def msg(texto, chat=ALERTAS):
    return {"update_id": 1, "message": {"chat": {"id": chat}, "text": texto}}


def boton(accion="enviar", bid=1, chat=ALERTAS, quien="Ana", texto=TEXTO_ALERTA):
    mensaje = {"message_id": 77, "chat": {"id": chat}}
    if texto:
        mensaje["text"] = texto
    return {"update_id": 2, "callback_query": {
        "id": "cb", "from": {"first_name": quien},
        "data": f"{accion}:{bid}", "message": mensaje}}


def leer_nivel(motor, db, nivel, bid=1):
    """Como el servidor: guarda la lectura y la pasa al motor."""
    # único por lectura (los microsegundos) y con formato ISO válido
    ts = (motor.reloj() + timedelta(microseconds=db.contar("lecturas"))).isoformat()
    db.guardar_lectura(bid, nivel, 100 - nivel, 3.9, ts)
    motor.procesar_lectura(db.obtener_basurero(bid), lectura(nivel, bid))


def fallar_sensor(motor, b):
    for _ in range(3):
        motor.lectura_invalida(b)


def asignaciones(db):
    return db._ejecutar("SELECT basurero_id, asignado_por, chat_id, estado,"
                        " ts_completado, vaciado_id FROM asignaciones ORDER BY id")


# ---- 1. Enviar a recolectar ----
def test_enviar_crea_asignacion_pendiente_sin_registrar_vaciado(bot, motor, db, sesion):
    leer_nivel(motor, db, 92)
    bot.procesar_update(boton())
    assert asignaciones(db) == [(1, "Ana", ALERTAS, "pendiente", None, None)]
    assert db.contar("vaciados") == 0
    assert sesion.textos("answerCallbackQuery") == ["Enviado a recolectar 🚛"]


def test_enviar_conserva_el_mensaje_y_quita_el_boton(bot, motor, db, sesion):
    leer_nivel(motor, db, 92)
    bot.procesar_update(boton())
    [edicion] = sesion.de("editMessageText")
    assert edicion["text"] == (
        TEXTO_ALERTA + "\n🚛 Enviado a recolectar por Ana a las 06:00")
    assert edicion["message_id"] == 77 and "reply_markup" not in edicion


def test_mensaje_sin_texto_solo_pierde_el_boton(bot, motor, db, sesion):
    leer_nivel(motor, db, 92)
    bot.procesar_update(boton(texto=None))
    assert sesion.de("editMessageText") == []
    assert len(sesion.de("editMessageReplyMarkup")) == 1


def test_aviso_a_la_cuadrilla_con_nivel_y_ubicacion(bot, motor, db, sesion, b1):
    leer_nivel(motor, db, 92)
    bot.procesar_update(boton())
    [aviso] = sesion.de("sendMessage")
    assert aviso["chat_id"] == str(CUADRILLA) and "reply_markup" not in aviso
    assert b1.nombre in aviso["text"] and "92.0%" in aviso["text"]
    [ubicacion] = sesion.de("sendLocation")
    assert (ubicacion["chat_id"], ubicacion["latitude"], ubicacion["longitude"]) == (
        str(CUADRILLA), b1.lat, b1.lon)


def test_sin_chat_de_cuadrilla_el_aviso_va_a_los_de_alertas(db, motor, sesion):
    tg = Telegram("T", "111,333", sesion=sesion, cuadrilla_chat_id="")
    Bot(tg, db, motor).procesar_update(boton())
    assert [d["chat_id"] for d in sesion.de("sendMessage")] == ["111", "333"]
    assert [d["chat_id"] for d in sesion.de("sendLocation")] == ["111", "333"]


def test_publica_la_orden_por_mqtt(bot, motor, db, publicados):
    leer_nivel(motor, db, 92)
    bot.procesar_update(boton())
    assert publicados == [("ciudadlimpia/basurero/1/recoleccion",
                           {"id": 1, "asignacion_id": 1, "ts": "2026-11-28T12:00:00Z"},
                           True)]


def test_si_mqtt_falla_el_aviso_sale_igual(tg, db, motor, sesion):
    def roto(*_):
        raise RuntimeError("broker caído")
    motor.publicar = roto
    Bot(tg, db, motor).procesar_update(boton())
    assert len(sesion.de("sendMessage")) == 1 and db.contar("asignaciones") == 1


def test_segundo_envio_responde_la_hora_y_no_crea_otra(bot, motor, db, sesion,
                                                       reloj, publicados):
    leer_nivel(motor, db, 92)
    bot.procesar_update(boton())
    reloj.avanzar(minutes=20)
    bot.procesar_update(boton(quien="Beto", chat=CUADRILLA))
    assert db.contar("asignaciones") == 1 and len(publicados) == 1
    assert sesion.textos("answerCallbackQuery")[1] == (
        "Ya fue enviado a recolectar a las 06:00")
    assert len(sesion.de("sendMessage")) == 1        # sin segundo aviso


def test_boton_de_alerta_vieja_con_basurero_vacio_no_crea_nada(bot, motor, db, sesion):
    """Con ese nivel el sensor nunca podría confirmar: quedaría pendiente."""
    leer_nivel(motor, db, 6)
    bot.procesar_update(boton())
    assert db.contar("asignaciones") == 0
    assert "No hace falta" in sesion.textos("answerCallbackQuery")[0]


def test_boton_recolectado_antiguo_ya_no_registra_nada(bot, db, sesion):
    bot.procesar_update(boton(accion="recolectado"))
    assert db.contar("vaciados") == 0 and db.contar("asignaciones") == 0
    assert "ya no se usa" in sesion.textos("answerCallbackQuery")[0]
    assert len(sesion.de("editMessageReplyMarkup")) == 1


# ---- 2. Confirmación por el sensor ----
def test_el_sensor_completa_la_asignacion(bot, motor, db, notif, reloj, b1):
    leer_nivel(motor, db, 92)
    bot.procesar_update(boton())
    reloj.avanzar(minutes=25, seconds=30)
    leer_nivel(motor, db, 5)
    [(vaciado_id, origen)] = db._ejecutar("SELECT id, origen FROM vaciados")
    assert origen == "automatico"
    [(_, _, _, estado, completado, enlazado)] = asignaciones(db)
    assert (estado, completado, enlazado) == (
        "completada", reloj().isoformat(), vaciado_id)
    assert notif.avisos == [
        f"✅ Vaciado confirmado por el sensor: Basurero {b1.nombre} (#1), "
        "de 92 % a 5 %, 25 minutos después de la asignación"]


def test_caida_de_40_o_menos_no_confirma(bot, motor, db, notif):
    leer_nivel(motor, db, 92)
    bot.procesar_update(boton())
    leer_nivel(motor, db, 52)
    assert asignaciones(db)[0][3] == "pendiente" and notif.avisos == []


def test_vaciado_sin_asignacion_previa_se_registra_y_avisa(motor, db, notif):
    leer_nivel(motor, db, 92)
    leer_nivel(motor, db, 5)
    assert db.contar("vaciados") == 1
    assert len(notif.avisos) == 1
    assert "Vaciado detectado sin asignación previa" in notif.avisos[0]


def test_vaciado_omitido_por_la_ventana_no_avisa_dos_veces(motor, db, notif, reloj):
    for _ in range(2):
        leer_nivel(motor, db, 92)
        leer_nivel(motor, db, 5)
        reloj.avanzar(minutes=1)
    assert db.contar("vaciados") == 1 and len(notif.avisos) == 1


def test_asignacion_posterior_a_un_vaciado_reciente_se_completa(bot, motor, db, reloj):
    """La ventana de 5 min no puede dejar una asignación pendiente para siempre."""
    leer_nivel(motor, db, 92)
    leer_nivel(motor, db, 5)
    reloj.avanzar(minutes=1)
    leer_nivel(motor, db, 80)
    bot.procesar_update(boton())
    reloj.avanzar(minutes=1)
    leer_nivel(motor, db, 4)
    assert db.contar("vaciados") == 2
    assert asignaciones(db)[0][3] == "completada"


def test_aviso_de_confirmacion_llega_a_alertas_y_cuadrilla(tg, db, reloj, sesion):
    motor = MotorAlertas(db, tg, reloj=reloj)
    leer_nivel(motor, db, 92)
    leer_nivel(motor, db, 5)
    destinos = [d["chat_id"] for d in sesion.de("sendMessage")
                if "sin asignación" in d["text"]]
    assert destinos == [str(ALERTAS), str(CUADRILLA)]


# ---- 3. Rojo sin repetición y recordatorio único ----
def test_pendiente_no_repite_rojo_y_recuerda_una_sola_vez(bot, motor, db, notif,
                                                          reloj, b1):
    leer_nivel(motor, db, 92)
    bot.procesar_update(boton())
    reloj.avanzar(minutes=59)
    leer_nivel(motor, db, 95)
    assert motor.revisar_pendientes() == []
    reloj.avanzar(minutes=1)
    leer_nivel(motor, db, 96)
    assert motor.revisar_pendientes() == [1]
    reloj.avanzar(minutes=90)
    leer_nivel(motor, db, 100)
    assert motor.revisar_pendientes() == []
    assert notif.tipos() == ["rojo"]
    assert notif.avisos == [
        f"⏰ Basurero {b1.nombre} (#1) sigue pendiente de recolección desde las 06:00"]


def test_recordatorio_tambien_en_amarillo(bot, motor, db, reloj):
    leer_nivel(motor, db, 75)
    bot.procesar_update(boton())
    reloj.avanzar(minutes=60)
    assert motor.revisar_pendientes() == [1]


def test_sin_recordatorio_si_bajo_a_verde(bot, motor, db, reloj, notif):
    leer_nivel(motor, db, 75)
    bot.procesar_update(boton())
    leer_nivel(motor, db, 60)
    reloj.avanzar(minutes=60)
    assert motor.revisar_pendientes() == [] and notif.avisos == []


def test_primera_alerta_roja_sale_aunque_se_asignara_en_amarillo(bot, motor, db,
                                                                 notif, reloj):
    leer_nivel(motor, db, 75)
    bot.procesar_update(boton())
    leer_nivel(motor, db, 91)
    reloj.avanzar(minutes=61)
    leer_nivel(motor, db, 95)
    assert notif.tipos() == ["amarillo", "rojo"]


def test_reiniciar_el_servidor_no_repite_rojo_ni_recordatorio(bot, motor, db, reloj,
                                                              notif):
    leer_nivel(motor, db, 92)
    bot.procesar_update(boton())
    reloj.avanzar(minutes=60)
    motor.revisar_pendientes()
    reiniciado = MotorAlertas(db, notif, reloj=reloj)
    reloj.avanzar(minutes=1)
    leer_nivel(reiniciado, db, 95)
    assert reiniciado.revisar_pendientes() == []
    assert notif.tipos() == ["rojo"] and len(notif.avisos) == 1


def test_tras_completar_vuelven_las_alertas_normales(bot, motor, db, notif, reloj):
    leer_nivel(motor, db, 92)
    bot.procesar_update(boton())
    leer_nivel(motor, db, 5)
    reloj.avanzar(minutes=10)
    leer_nivel(motor, db, 93)
    reloj.avanzar(minutes=60)
    leer_nivel(motor, db, 94)
    assert notif.tipos() == ["rojo", "rojo", "rojo"]


# ---- 4. Confirmación manual como respaldo ----
def test_manual_con_sensor_en_falla_completa_la_asignacion(bot, motor, db, b1, sesion):
    leer_nivel(motor, db, 92)
    bot.procesar_update(boton())
    fallar_sensor(motor, b1)
    bot.procesar_update(boton("manual", chat=CUADRILLA))
    [(vaciado_id, origen, chat)] = db._ejecutar(
        "SELECT id, origen, chat_id FROM vaciados")
    assert (origen, chat) == ("manual", CUADRILLA)
    assert asignaciones(db)[0][3] == "completada"
    assert asignaciones(db)[0][5] == vaciado_id
    assert "confirmado manualmente por Ana" in sesion.textos("editMessageText")[-1]


def test_manual_sin_falla_se_rechaza(bot, motor, db, sesion):
    leer_nivel(motor, db, 92)
    bot.procesar_update(boton())
    bot.procesar_update(boton("manual"))
    assert db.contar("vaciados") == 0 and asignaciones(db)[0][3] == "pendiente"
    assert "no está en falla" in sesion.textos("answerCallbackQuery")[-1]


def test_manual_se_rechaza_cuando_el_sensor_se_recupera(bot, motor, db, b1):
    fallar_sensor(motor, b1)
    leer_nivel(motor, db, 92)
    bot.procesar_update(boton("manual"))
    assert db.contar("vaciados") == 0


def test_lectura_vacia_tras_confirmacion_manual_no_duplica(bot, motor, db, b1, notif):
    leer_nivel(motor, db, 92)
    fallar_sensor(motor, b1)
    bot.procesar_update(boton("manual"))
    leer_nivel(motor, db, 4)
    assert db.contar("vaciados") == 1 and notif.avisos == []


# ---- 5. Seguridad ----
def test_chat_extraño_recibe_una_sola_respuesta_y_deja_warning(bot, db, sesion, caplog):
    with caplog.at_level(logging.WARNING, logger="bot"):
        bot.procesar_update(msg("/estado", chat=EXTRAÑO))
        bot.procesar_update(msg("hola", chat=EXTRAÑO))
        bot.procesar_update(boton(chat=EXTRAÑO))
        bot.procesar_update(boton("manual", chat=EXTRAÑO))
    assert sesion.de("sendMessage") == [
        {"chat_id": EXTRAÑO, "text": "No tenés acceso a este bot"}]
    assert sesion.textos("answerCallbackQuery") == ["", ""]
    avisos = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(avisos) == 4 and all(str(EXTRAÑO) in a for a in avisos)
    assert db.contar("asignaciones") == 0 and db.contar("vaciados") == 0


def test_pulsacion_de_chat_extraño_se_responde_en_el_boton(bot, db, sesion):
    bot.procesar_update(boton(chat=EXTRAÑO))
    bot.procesar_update(boton(chat=EXTRAÑO))
    # la segunda se contesta sin texto, para que el botón no quede cargando
    assert sesion.textos("answerCallbackQuery") == ["No tenés acceso a este bot", ""]
    assert db.contar("asignaciones") == 0


def test_la_cuadrilla_puede_usar_comandos(bot, sesion):
    bot.procesar_update(msg("/pendientes", chat=CUADRILLA))
    assert sesion.de("sendMessage")[0]["chat_id"] == CUADRILLA
    assert "No hay recolecciones pendientes" in sesion.textos()[0]


# ---- 6. Comandos ----
@pytest.mark.parametrize("comando", ["/start", "/ayuda"])
def test_start_y_ayuda_listan_los_comandos(bot, sesion, comando):
    bot.procesar_update(msg(comando))
    [texto] = sesion.textos()
    for c in ("/estado", "/criticos", "/pendientes", "/ayuda"):
        assert c in texto


def test_pendientes_muestra_el_tiempo_que_llevan(bot, motor, db, sesion, reloj):
    leer_nivel(motor, db, 92, 1)
    leer_nivel(motor, db, 80, 2)
    bot.procesar_update(boton(bid=1))
    reloj.avanzar(minutes=50)
    bot.procesar_update(boton(bid=2, quien="Beto"))
    reloj.avanzar(minutes=15)
    bot.procesar_update(msg("/pendientes"))
    texto = sesion.textos()[-1]
    assert "(#1): hace 1 h 5 min (desde las 06:00, por Ana)" in texto
    assert "(#2): hace 15 min (desde las 06:50, por Beto)" in texto


class _DetenerTras:
    def __init__(self, vueltas):
        self.vueltas = vueltas

    def is_set(self):
        self.vueltas -= 1
        return self.vueltas < 0

    def wait(self, _):
        pass


def test_registra_los_comandos_al_arrancar(bot, sesion):
    bot.correr(_DetenerTras(2))
    [llamada] = sesion.de("setMyCommands")
    assert sesion.llamadas[0][0] == "setMyCommands"
    assert [c["command"] for c in llamada["commands"]] == [c for c, _ in COMANDOS]
    assert {"start", "ayuda", "pendientes"} <= {c for c, _ in COMANDOS}


def test_reintenta_registrar_comandos_si_fallo_al_arrancar(bot, tg):
    intentos = iter([False, True])
    hechos = []
    tg.registrar_comandos = lambda c: hechos.append(c) or next(intentos)
    bot.sondear_una_vez = lambda *a, **k: True
    bot.correr(_DetenerTras(3))
    assert len(hechos) == 2


# ---- 7. Simulador ----
class Segundos:
    t = 0.0

    def __call__(self):
        return self.t


def simulacion(**kw):
    reloj = Segundos()
    return Simulacion(reloj=reloj, azar=random.Random(1), **kw), reloj


def test_al_llegar_a_100_se_queda_lleno():
    sim, _ = simulacion(rapido=True)
    for _ in range(100):
        nivel = sim.avanzar(1)
    assert nivel == 100


@pytest.mark.parametrize("rapido, minimo, maximo", [(False, 10, 30), (True, 3, 8)])
def test_la_orden_vacia_tras_la_espera_del_camion(rapido, minimo, maximo):
    sim, reloj = simulacion(rapido=rapido)
    sim.niveles[1] = 100.0
    espera = sim.recibir_orden("ciudadlimpia/basurero/1/recoleccion", b"{}")
    assert minimo <= espera <= maximo
    reloj.t = espera - 0.1
    assert sim.avanzar(1) == 100
    reloj.t = espera
    assert 0 <= sim.avanzar(1) <= 8
    assert sim.avanzar(1) > 0 and not sim.camiones   # vuelve a llenarse


def test_ordenes_repetidas_o_desconocidas_se_ignoran():
    sim, _ = simulacion()
    assert sim.recibir_orden("ciudadlimpia/basurero/1/recoleccion", b"{}") is not None
    assert sim.recibir_orden("ciudadlimpia/basurero/1/recoleccion", b"{}") is None
    assert sim.recibir_orden("ciudadlimpia/basurero/99/recoleccion", b"{}") is None
    assert sim.recibir_orden("ciudadlimpia/basurero/2/nivel", b"{}") is None


def test_auto_vaciar_conserva_el_comportamiento_viejo():
    sim, _ = simulacion(rapido=True, auto_vaciar=True)
    niveles = [sim.avanzar(1) for _ in range(40)]
    assert 5.0 in niveles


# ---- migración ----
def test_migracion_agrega_asignaciones_sin_perder_datos(tmp_path):
    ruta = str(tmp_path / "anterior.db")
    con = sqlite3.connect(ruta)
    con.executescript("""
        CREATE TABLE vaciados(id INTEGER PRIMARY KEY AUTOINCREMENT,
            basurero_id INTEGER NOT NULL, ts TEXT NOT NULL, chat_id INTEGER,
            origen TEXT NOT NULL DEFAULT 'automatico');
        INSERT INTO vaciados(basurero_id, ts) VALUES (1, '2026-11-01T00:00:00+00:00');
    """)
    con.commit()
    con.close()
    d = BaseDatos(ruta)
    assert d.contar("vaciados") == 1 and d.contar("asignaciones") == 0
    d.crear_asignacion(1, "2026-11-28T00:00:00+00:00", "Ana", 111)
    assert BaseDatos(ruta).contar("asignaciones") == 1   # abrir otra vez no borra


def test_la_bd_no_admite_dos_pendientes_del_mismo_basurero(db):
    db.crear_asignacion(1, "2026-11-28T00:00:00+00:00", "Ana", 111)
    with pytest.raises(sqlite3.IntegrityError):
        db.crear_asignacion(1, "2026-11-28T00:01:00+00:00", "Beto", 111)
