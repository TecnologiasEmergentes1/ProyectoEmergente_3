"""Pronóstico de llenado y dónde se muestra. Sin red."""
import json
from datetime import datetime, timezone

import pytest

from backend import agente, datos, preguntas
from backend.prediccion import horas_hasta_lleno, texto_pronostico
from backend.telegram import Telegram
from tests.test_recoleccion import bot, publicados, sesion, tg  # noqa: F401 (fixtures)
from tests.test_recoleccion import msg

# 19:30 UTC = 13:30 en Honduras
AHORA = datetime(2026, 11, 28, 19, 30, tzinfo=timezone.utc)
RAPIDO = "llenado muy rápido: "


@pytest.mark.parametrize("nivel, velocidad, esperado", [
    (70, 0.0, "sin llenado notable"),
    (70, -8.0, "sin llenado notable"),
    (70, 0.4, "sin llenado notable"),
    (70, None, "calculando (pocos datos)"),
    (98, 0.0, "ya está lleno"),
    (99, None, "ya está lleno"),
    (99, 5000.0, "ya está lleno"),
    (100, -3.0, "ya está lleno"),
    (None, 10.0, None),
    (97.5, 300.0, RAPIDO + "se llena en menos de 1 min (13:30)"),   # 30 s
    (80, 30.0, "se llena en ~40 min (14:10)"),
    (50, 10.0, "se llena en ~5 h (18:30)"),
    (28, 1.0, "se llena en más de 2 días (01/12 13:30)"),           # 3 días
    (52, 1.0, "se llena en ~48 h (30/11 13:30)"),                   # 48 h justas
    (40, 60.0, "se llena en ~1 h (14:30)"),
    (70, 100.0, "se llena en ~18 min (13:48)"),                     # 100 no es "más"
    (70, 101.0, RAPIDO + "se llena en ~18 min (13:47)"),
])
def test_texto(nivel, velocidad, esperado):
    assert texto_pronostico(nivel, velocidad, AHORA) == esperado


def test_horas():
    assert horas_hasta_lleno(75, 0.5) == 50.0   # justo en el mínimo sí cuenta
    assert horas_hasta_lleno(75, 0.49) is None
    assert horas_hasta_lleno(98, -1) == 0.0


def test_la_fecha_se_decide_en_hora_de_honduras():
    # 23:00 UTC + 2 h cambia de día en UTC pero no en Honduras
    tarde = AHORA.replace(hour=23, minute=0)
    assert texto_pronostico(80, 10.0, tarde) == "se llena en ~2 h (19:00)"


def guardar(db, lecturas, bid=1):
    """lecturas: (nivel, "MM:SS") de las 11 (el reloj falso marca las 12:00 UTC)."""
    for nivel, hora in lecturas:
        db.guardar_lectura(bid, nivel, 100 - nivel, 3.9, f"2026-11-28T11:{hora}Z")


# Modo --rapido: 5 puntos cada 5 s
RAFAGA = [(71, "59:45"), (76, "59:50"), (81, "59:55")]
ESPERADO = RAPIDO + "se llena en menos de 1 min (06:00)"


def pronostico(db, reloj, nivel, bid=1):
    return datos.pronostico_de(db, bid, nivel, reloj())


def test_caso_rapido(db, reloj):
    guardar(db, RAFAGA)
    assert datos.velocidad(db.lecturas_recientes(1)) == 3600.0
    assert datos.basureros(db, reloj())[0]["velocidad_pct_h"] == 3600.0
    assert pronostico(db, reloj, 81) == ESPERADO


def test_con_dos_lecturas_faltan_datos(db, reloj):
    guardar(db, RAFAGA[1:])
    assert datos.velocidad(db.lecturas_recientes(1)) is None
    assert pronostico(db, reloj, 81) == "calculando (pocos datos)"


def test_las_lecturas_se_cuentan_desde_el_ultimo_vaciado(db, reloj):
    guardar(db, [(80, "59:30"), (90, "59:35"), (99, "59:40"), (5, "59:45"),
                 (10, "59:50")])
    assert pronostico(db, reloj, 10) == "calculando (pocos datos)"
    guardar(db, [(15, "59:55")])
    assert pronostico(db, reloj, 15).startswith(RAPIDO)


@pytest.mark.parametrize("niveles", [(75, 75, 75), (80, 77, 75)])
def test_velocidad_cero_o_negativa_con_datos_suficientes(db, reloj, niveles):
    guardar(db, zip(niveles, ("20:00", "30:00", "40:00")))
    assert pronostico(db, reloj, niveles[-1]) == "sin llenado notable"


@pytest.mark.parametrize("valor, faltan", [
    ("2", False), ("4", True), ("1", False), ("abc", False), ("", False)])
def test_minimo_de_lecturas_configurable(db, reloj, monkeypatch, valor, faltan):
    monkeypatch.setenv("PREDICCION_MIN_LECTURAS", valor)
    guardar(db, RAFAGA)     # 3 lecturas
    assert (pronostico(db, reloj, 81) == "calculando (pocos datos)") is faltan


def test_la_ruta_y_la_ia_reciben_el_mismo_texto(bot, sesion, db, monkeypatch):
    enviado = []

    def post(url, **kw):
        enviado.append(kw["json"]["messages"])
        raise agente.requests.ConnectionError()
    monkeypatch.setattr(agente.requests, "post", post)
    for var, valor in (("LLM_API_KEY", "k"), ("LLM_BASE_URL", "https://x.invalid"),
                       ("LLM_MODEL", "m")):
        monkeypatch.setenv(var, valor)
    guardar(db, [(91, "59:45"), (93, "59:50"), (95, "59:55")], 1)
    guardar(db, [(70, "20:00"), (80, "30:00"), (90, "40:00")], 2)
    guardar(db, [(99, "59:55")], 3)
    bot.procesar_update(msg("/ruta"))
    [[sistema, usuario]] = enviado
    assert "No calcules ni inventes velocidades" in sistema["content"]
    assert "velocidad_pct_h" not in usuario["content"] + sistema["content"]
    paradas = json.loads(usuario["content"])["paradas"]
    assert len(paradas) == 3
    texto = sesion.textos()[-1]
    for p in paradas:
        assert "horas_hasta_lleno" not in p
        assert f"Pronóstico: {p['pronostico']}" in texto
    assert texto.count("Pronóstico:") == 3 and "Llenado:" not in texto


def test_las_herramientas_dan_el_mismo_texto(db, reloj):
    guardar(db, RAFAGA)
    fila = preguntas.Herramientas(db, reloj).estado_basureros()["basureros"][0]
    assert fila["pronostico"] == ESPERADO
    assert "velocidad_pct_h" not in fila
    assert "No calcules ni\ninventes velocidades" in preguntas.PROMPT_SISTEMA


def test_en_estado(bot, sesion, db):
    guardar(db, RAFAGA)
    bot.procesar_update(msg("/estado"))
    [texto] = sesion.textos()
    assert f"Pronóstico: {ESPERADO}" in texto
    assert texto.count("Pronóstico:") == 1                  # sin lecturas, nada


@pytest.mark.parametrize("tipo, lleva", [
    ("amarillo", True), ("rojo", True),
    ("sensor_falla", False), ("sin_comunicacion", False)])
def test_en_las_alertas(db, reloj, sesion, b1, tipo, lleva):
    guardar(db, RAFAGA)
    tg = Telegram("T", "111", sesion=sesion, predecir=lambda bid, nivel:
                  datos.pronostico_de(db, bid, nivel, reloj()))
    tg.enviar_alerta(b1, tipo, 81.0, "2026-11-28T11:59:55Z")
    assert (f"Pronóstico: {ESPERADO}" in sesion.textos()[0]) is lleva


def test_la_alerta_sale_aunque_falle_el_pronostico(sesion, b1):
    def rota(*_):
        raise RuntimeError("x")
    tg = Telegram("T", "111", sesion=sesion, predecir=rota)
    assert tg.enviar_alerta(b1, "rojo", 95.0, "2026-11-28T23:40:00Z")
    assert "Pronóstico" not in sesion.textos()[0]


def test_la_urgencia_de_la_ruta_usa_la_misma_funcion():
    b = {"nivel_pct": 76, "velocidad_pct_h": 2.1}
    assert agente._horas_hasta_lleno(b) == horas_hasta_lleno(76, 2.1)
