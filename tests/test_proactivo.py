"""Agente proactivo: disparo, anti-spam y cierre. Sin red (no hay key de LLM)."""
import logging
import threading
from datetime import time, timedelta

import pytest

from backend import agente, proactivo
from backend.proactivo import AgenteProactivo, Config
from tests.test_recoleccion import ALERTAS, bot, publicados, sesion, tg  # noqa: F401
from tests.test_recoleccion import boton, leer_nivel, msg


def crear(bot, **kw):
    return AgenteProactivo(bot, Config(activo=True, **kw))


def rutas(db):
    return db._ejecutar("SELECT orden_json, estado, chat_id FROM rutas ORDER BY id")


def decidir(bot, ruta_id, accion="rechazar"):
    bot.procesar_update(boton(accion, ruta_id))


def test_dispara_con_dos_rojos(bot, motor, db, sesion, publicados):
    leer_nivel(motor, db, 95, 1)
    leer_nivel(motor, db, 92, 2)
    sesion.llamadas.clear()
    assert crear(bot).revisar() == 1
    [envio] = sesion.de("sendMessage")          # solo al supervisor
    assert envio["chat_id"] == str(ALERTAS)
    assert envio["text"].startswith("🤖 Propuesta automática\n🗺️ Ruta propuesta #1")
    assert "(orden calculado sin IA)" in envio["text"]
    [fila] = envio["reply_markup"]["inline_keyboard"]
    assert [b["callback_data"] for b in fila] == ["aprobar:1", "rechazar:1"]
    assert rutas(db)[0][1:] == ("pendiente", None)
    assert db.contar("asignaciones") == 0 and publicados == []


def test_no_dispara_con_un_rojo(bot, motor, db, sesion):
    leer_nivel(motor, db, 95, 1)
    leer_nivel(motor, db, 85, 2)
    sesion.llamadas.clear()
    assert crear(bot).revisar() is None
    assert sesion.llamadas == [] and db.contar("rutas") == 0


def test_los_rojos_con_asignacion_pendiente_no_cuentan(bot, motor, db, b1):
    leer_nivel(motor, db, 95, 1)
    leer_nivel(motor, db, 92, 2)
    motor.asignar_recoleccion(b1, "Ana", ALERTAS)
    assert crear(bot).revisar() is None


def dos_rojos(motor, db):
    leer_nivel(motor, db, 95, 1)
    leer_nivel(motor, db, 92, 2)


def test_no_repite_con_una_ruta_pendiente(bot, motor, db, reloj, sesion):
    dos_rojos(motor, db)
    a = crear(bot)
    assert a.revisar() == 1
    leer_nivel(motor, db, 99, 3)                # paradas nuevas, pero hay pendiente
    reloj.avanzar(hours=5)
    assert a.revisar() is None
    assert db.contar("rutas") == 1


def test_una_ruta_pendiente_de_ruta_tambien_frena(bot, motor, db):
    dos_rojos(motor, db)
    bot.procesar_update(msg("/ruta"))
    assert crear(bot).revisar() is None


def test_respeta_el_cooldown(bot, motor, db, reloj):
    dos_rojos(motor, db)
    a = crear(bot)
    a.revisar()
    decidir(bot, 1)
    leer_nivel(motor, db, 99, 3)
    reloj.avanzar(minutes=29)
    assert a.revisar() is None
    reloj.avanzar(minutes=1)
    assert a.revisar() == 2


@pytest.mark.parametrize("accion", ["rechazar", "aprobar"])
def test_no_repite_las_mismas_paradas_sin_cambios(bot, motor, db, reloj, b1, accion):
    dos_rojos(motor, db)
    a = crear(bot)
    a.revisar()
    decidir(bot, 1, accion)
    if accion == "aprobar":                     # se cancelan: vuelven a ser candidatas
        for bid in (1, 2):
            motor.cancelar_recoleccion(db.obtener_basurero(bid))
    reloj.avanzar(hours=2)
    assert a.revisar() is None and db.contar("rutas") == 1


def test_vuelve_a_proponer_si_una_parada_se_vacio(bot, motor, db, reloj):
    dos_rojos(motor, db)
    a = crear(bot)
    a.revisar()
    decidir(bot, 1)
    reloj.avanzar(hours=1)
    leer_nivel(motor, db, 5, 1)
    leer_nivel(motor, db, 95, 1)
    assert a.revisar() == 2


def test_vuelve_a_proponer_si_una_parada_cambio_de_color(bot, motor, db, reloj):
    dos_rojos(motor, db)
    leer_nivel(motor, db, 85, 3)
    a = crear(bot)
    a.revisar()
    decidir(bot, 1)
    reloj.avanzar(hours=1)
    assert a.revisar() is None
    leer_nivel(motor, db, 91, 3)
    assert a.revisar() == 2


def test_hora_fija(bot, motor, db, reloj):
    leer_nivel(motor, db, 95, 1)                # un solo rojo
    a = crear(bot, hora_fija=time(6, 30))       # 06:00 en Honduras ahora
    reloj.avanzar(minutes=29)
    assert a.revisar() is None
    reloj.avanzar(minutes=2)                    # se cruzó las 06:30
    assert a.revisar() == 1
    decidir(bot, 1)
    reloj.avanzar(hours=1)
    assert a.revisar() is None                  # una vez al día


def test_arrancar_despues_de_la_hora_fija_no_dispara(bot, motor, db, reloj):
    leer_nivel(motor, db, 95, 1)
    a = crear(bot, hora_fija=time(5, 0))
    reloj.avanzar(minutes=1)
    assert a.revisar() is None


def test_si_la_ia_falla_usa_el_respaldo(bot, motor, db, sesion, monkeypatch):
    def caido(*a, **k):
        raise agente.requests.ConnectionError()
    monkeypatch.setattr(agente.requests, "post", caido)
    for var, valor in (("LLM_API_KEY", "k"), ("LLM_BASE_URL", "https://x.invalid"),
                       ("LLM_MODEL", "m")):
        monkeypatch.setenv(var, valor)
    dos_rojos(motor, db)
    assert crear(bot).revisar() == 1
    assert "(orden calculado sin IA)" in sesion.textos()[-1]


def test_el_hilo_propone_y_se_detiene_limpio(bot, motor, db, monkeypatch):
    dos_rojos(motor, db)
    propuesto = threading.Event()
    original = bot.enviar_propuesta

    def anotar(*a, **k):
        resultado = original(*a, **k)
        propuesto.set()
        return resultado
    monkeypatch.setattr(bot, "enviar_propuesta", anotar)
    detener = threading.Event()
    a = crear(bot, revision_seg=0.01).iniciar(detener)
    assert propuesto.wait(5)
    assert a._hilo.daemon
    detener.set()
    assert a.esperar_cierre(5)


def test_un_error_no_mata_el_hilo(bot, monkeypatch, caplog):
    llamadas = threading.Semaphore(0)

    def roto(self):
        llamadas.release()
        raise RuntimeError("x")
    monkeypatch.setattr(AgenteProactivo, "revisar", roto)
    detener = threading.Event()
    a = crear(bot, revision_seg=0.01).iniciar(detener)
    with caplog.at_level(logging.ERROR):
        assert llamadas.acquire(timeout=5) and llamadas.acquire(timeout=5)
    detener.set()
    assert a.esperar_cierre(5)


def test_config_por_defecto():
    assert proactivo.leer_config() == Config()
    assert Config().activo is False


def test_config_del_entorno(monkeypatch):
    for var, valor in (("PROACTIVO", "1"), ("MIN_ROJOS", "3"), ("COOLDOWN_MIN", "0"),
                       ("HORA_FIJA", "07:30"), ("REVISION_SEG", "15")):
        monkeypatch.setenv(f"AGENTE_{var}", valor)
    assert proactivo.leer_config() == Config(
        True, 3, timedelta(0), time(7, 30), 15)


def test_config_invalida_usa_los_valores_por_defecto(monkeypatch):
    for var, valor in (("MIN_ROJOS", "0"), ("COOLDOWN_MIN", "-1"),
                       ("HORA_FIJA", "25:00"), ("REVISION_SEG", "abc")):
        monkeypatch.setenv(f"AGENTE_{var}", valor)
    assert proactivo.leer_config() == Config()
