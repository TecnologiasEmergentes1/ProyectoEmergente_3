"""Tiempo estimado a 100 % y dónde se muestra. Sin red."""
from datetime import datetime, timezone

import pytest

from backend import agente
from backend.prediccion import horas_hasta_lleno, texto_prediccion
from backend.telegram import Telegram
from tests.test_recoleccion import bot, publicados, sesion, tg  # noqa: F401 (fixtures)
from tests.test_recoleccion import msg

# 19:30 UTC = 13:30 en Honduras
AHORA = datetime(2026, 11, 28, 19, 30, tzinfo=timezone.utc)


@pytest.mark.parametrize("nivel, velocidad, esperado", [
    (70, 0.0, "sin llenado notable"),
    (70, -8.0, "sin llenado notable"),
    (70, 0.4, "sin llenado notable"),
    (70, None, "sin llenado notable"),
    (70, 10.0, "se llena en ~3 h (16:30)"),
    (70, 600.0, "se llena en ~3 min (13:33)"),
    (99.9, 5000.0, "se llena en ~1 min (13:30)"),
    (100, 10.0, "lleno"),
    (100, 0.0, "lleno"),
    (100, None, "lleno"),
    (None, 10.0, None),
])
def test_texto(nivel, velocidad, esperado):
    assert texto_prediccion(nivel, velocidad, AHORA) == esperado


def test_horas():
    assert horas_hasta_lleno(75, 0.5) == 50.0   # justo en el mínimo sí cuenta
    assert horas_hasta_lleno(75, 0.49) is None
    assert horas_hasta_lleno(100, -1) == 0.0


def test_si_no_es_hoy_en_honduras_lleva_la_fecha():
    # 13:30 + 20 h = 09:30 del día siguiente
    assert texto_prediccion(80, 1.0, AHORA) == "se llena en ~20 h (29/11 09:30)"
    # 23:00 UTC + 2 h cambia de día en UTC pero no en Honduras
    tarde = AHORA.replace(hour=23, minute=0)
    assert texto_prediccion(80, 10.0, tarde) == "se llena en ~2 h (19:00)"


def llenar(db, bid=1):
    """De 60 a 80 % en 20 minutos: 60 puntos por hora (reloj falso: 12:00 UTC)."""
    for nivel, hora in ((60, "11:40"), (80, "12:00")):
        db.guardar_lectura(bid, nivel, 100 - nivel, 3.9, f"2026-11-28T{hora}:00Z")


ESPERADO = "Llenado: se llena en ~20 min (06:20)"


def test_en_estado(bot, sesion, db):
    llenar(db)
    bot.procesar_update(msg("/estado"))
    [texto] = sesion.textos()
    assert ESPERADO in texto and texto.count("Llenado:") == 1  # sin lecturas, nada


def test_en_cada_parada_de_la_ruta(bot, sesion, db):
    llenar(db, 1)
    llenar(db, 2)
    bot.procesar_update(msg("/ruta"))
    assert sesion.textos()[-1].count(ESPERADO) == 2


@pytest.mark.parametrize("tipo, lleva", [
    ("amarillo", True), ("rojo", True),
    ("sensor_falla", False), ("sin_comunicacion", False)])
def test_en_las_alertas(sesion, b1, tipo, lleva):
    tg = Telegram("T", "111", sesion=sesion,
                  predecir=lambda bid, nivel: "se llena en ~3 h (16:30)")
    tg.enviar_alerta(b1, tipo, 75.0, "2026-11-28T23:40:00Z")
    assert ("Llenado: se llena en ~3 h (16:30)" in sesion.textos()[0]) is lleva


def test_la_alerta_sale_aunque_falle_la_prediccion(sesion, b1):
    def rota(*_):
        raise RuntimeError("x")
    tg = Telegram("T", "111", sesion=sesion, predecir=rota)
    assert tg.enviar_alerta(b1, "rojo", 95.0, "2026-11-28T23:40:00Z")
    assert "Llenado" not in sesion.textos()[0]


def test_la_urgencia_de_la_ruta_usa_la_misma_funcion():
    b = {"nivel_pct": 76, "velocidad_pct_h": 2.1}
    assert agente._horas_hasta_lleno(b) == horas_hasta_lleno(76, 2.1)
