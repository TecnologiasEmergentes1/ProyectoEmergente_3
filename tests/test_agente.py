"""Resumen de la ruta con LLM. requests.post siempre es simulado: sin red."""
import json
import logging

import pytest
import requests

from backend import agente
from tests.test_recoleccion import bot, publicados, sesion, tg  # noqa: F401 (fixtures)

CLAVE = "clave-secreta"


def basurero(bid, nivel, edad=2, pendiente=False):
    return {"id": bid, "nombre": f"B{bid}", "lat": 14.0, "lon": -87.0,
            "nivel_pct": nivel, "bateria_v": 3.9, "minutos_en_rojo": 0,
            "pendiente": pendiente, "antiguedad_min": edad, "velocidad_pct_h": 1.0}


# Sin entrada configurada (estas pruebas) el orden es por nivel: 2, 1, 3
BASUREROS = [basurero(1, 92), basurero(2, 99), basurero(3, 75), basurero(4, 20)]


class Respuesta:
    def __init__(self, contenido=None, status=200, cuerpo=None):
        self.status_code = status
        if not isinstance(contenido, str):
            contenido = json.dumps(contenido)
        self.cuerpo = cuerpo or {"choices": [{"message": {"content": contenido}}]}

    def json(self):
        if isinstance(self.cuerpo, Exception):
            raise self.cuerpo
        return self.cuerpo


class PostFalso:
    def __init__(self):
        self.llamadas = []
        self.resultado = Respuesta({"resumen": "Primero #2, que está lleno"})

    def __call__(self, url, **kw):
        self.llamadas.append((url, kw))
        if isinstance(self.resultado, Exception):
            raise self.resultado
        return self.resultado


@pytest.fixture
def post(monkeypatch):
    falso = PostFalso()
    monkeypatch.setattr(agente.requests, "post", falso)
    monkeypatch.setenv("LLM_API_KEY", CLAVE)
    monkeypatch.setenv("LLM_BASE_URL", "https://llm.invalid/v1/")
    monkeypatch.setenv("LLM_MODEL", "modelo-x")
    return falso


def enviados(post):
    [(_, kw)] = post.llamadas
    return json.loads(kw["json"]["messages"][1]["content"])


def es_respaldo(r, caplog, motivo):
    assert r["orden"] == [2, 1, 3]
    assert r["resumen"].endswith("(orden calculado sin IA)")
    assert motivo in caplog.text and CLAVE not in caplog.text


def test_respuesta_correcta(post):
    r = agente.proponer_ruta(BASUREROS)
    assert r["orden"] == [2, 1, 3]
    assert r["resumen"].startswith("Primero #2, que está lleno")
    assert agente.SIN_IA not in r["resumen"]
    [(url, kw)] = post.llamadas
    assert url == "https://llm.invalid/v1/chat/completions"
    assert kw["headers"] == {"Authorization": f"Bearer {CLAVE}"}
    assert kw["timeout"] == 10
    assert kw["json"]["model"] == "modelo-x"
    assert kw["json"]["response_format"] == {"type": "json_object"}
    sistema = kw["json"]["messages"][0]["content"]
    assert "No podés cambiar el orden" in sistema
    assert "no podés despachar" in sistema


def test_al_modelo_va_la_ruta_ya_calculada(post):
    agente.proponer_ruta([
        basurero(2, 20), basurero(3, 95, pendiente=True), basurero(1, 75),
        basurero(4, 95, edad=31), basurero(5, None, edad=None)])
    datos = enviados(post)
    assert [(p["id"], p["tipo"], p["sin_comunicacion"]) for p in datos["paradas"]] == [
        (1, "amarillo de paso", False), (4, "rojo", True)]
    assert datos["paradas"][0] == {
        "id": 1, "tipo": "amarillo de paso", "nivel_pct": 75,
        "velocidad_pct_h": 1.0, "horas_hasta_lleno": 25.0,
        "lat": 14.0, "lon": -87.0, "antiguedad_min": 2, "sin_comunicacion": False}


def test_las_lecturas_viejas_quedan_al_final(post):
    r = agente.proponer_ruta([basurero(1, 75), basurero(2, 99, edad=90)])
    assert r["orden"] == [1, 2]
    assert "lectura vieja: #2" in r["resumen"]


def test_sin_candidatos_no_se_consulta(post):
    assert agente.proponer_ruta([basurero(1, 20)])["orden"] == []
    assert post.llamadas == []


def test_el_resumen_se_limita_a_cuatro_lineas(post):
    post.resultado = Respuesta({"resumen": "a\n\nb\nc\nd\ne"})
    r = agente.proponer_ruta(BASUREROS)
    assert r["resumen"].startswith("a\nb\nc\nd Sin entrada")


@pytest.mark.parametrize("respuesta", [
    Respuesta("esto no es JSON"),
    Respuesta([1, 2, 3]),
    Respuesta({"orden": [2, 1, 3]}),
    Respuesta(cuerpo={"error": "algo"}),
    Respuesta(cuerpo={"choices": []}),
    Respuesta(cuerpo=ValueError("cuerpo no es JSON")),
    Respuesta({"resumen": " "}),
    Respuesta({"resumen": 7}),
])
def test_json_invalido(post, caplog, respuesta):
    post.resultado = respuesta
    es_respaldo(agente.proponer_ruta(BASUREROS), caplog, "respuesta inválida")


@pytest.mark.parametrize("contenido", [
    {"orden": [3, 1, 2], "resumen": "x"},
    {"orden": [2, 1, 99], "resumen": "x"},
    {"resumen": "Pasar por #99"},
], ids=["cambia el orden", "id inventado en el orden", "id inventado en el texto"])
def test_el_modelo_no_puede_cambiar_ni_inventar(post, caplog, contenido):
    post.resultado = Respuesta(contenido)
    es_respaldo(agente.proponer_ruta(BASUREROS), caplog, "respuesta inválida")


@pytest.mark.parametrize("error, motivo", [
    (requests.ConnectTimeout(), "timeout"),
    (requests.ReadTimeout(), "timeout"),
    (requests.ConnectionError(), "error de red"),
    (RuntimeError(CLAVE), "error inesperado"),
])
def test_timeout_y_errores(post, caplog, error, motivo):
    post.resultado = error
    es_respaldo(agente.proponer_ruta(BASUREROS), caplog, motivo)


@pytest.mark.parametrize("status", [429, 500])
def test_429_y_otros_estados_http(post, caplog, status):
    post.resultado = Respuesta(status=status)
    es_respaldo(agente.proponer_ruta(BASUREROS), caplog, f"HTTP {status}")


@pytest.mark.parametrize("variable", ["LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"])
def test_sin_key_o_sin_configuracion(post, caplog, monkeypatch, variable):
    monkeypatch.setenv(variable, "")
    es_respaldo(agente.proponer_ruta(BASUREROS), caplog, variable)
    assert post.llamadas == []


@pytest.mark.parametrize("valor, esperado", [
    ("3.5", 3.5), ("", 10), ("abc", 10), ("-1", 10), ("0", 10), ("inf", 10)])
def test_llm_timeout(post, monkeypatch, valor, esperado):
    monkeypatch.setenv("LLM_TIMEOUT", valor)
    agente.proponer_ruta(BASUREROS)
    assert post.llamadas[0][1]["timeout"] == esperado


# ---- datos que arma el bot (reloj falso: 2026-11-28 12:00 UTC) ----
def leer(db, bid, nivel, hora):
    db.guardar_lectura(bid, nivel, 100 - nivel, 3.9, f"2026-11-28T{hora}:00Z")


def test_el_bot_calcula_antiguedad_y_velocidad(bot, db):
    # Basurero 1: el tramo anterior al vaciado no cuenta (10 puntos en 20 min).
    for nivel, hora in ((95, "11:00"), (10, "11:30"), (15, "11:40"), (20, "11:50")):
        leer(db, 1, nivel, hora)
    # Basurero 2: la lectura de hace más de una hora queda fuera de la ventana.
    for nivel, hora in ((10, "09:00"), (70, "10:45"), (80, "11:15")):
        leer(db, 2, nivel, hora)
    d1, d2, d3, *_ = bot._datos_para_ruta()
    assert (d1["antiguedad_min"], d1["velocidad_pct_h"]) == (10, 30.0)
    assert (d2["antiguedad_min"], d2["velocidad_pct_h"]) == (45, 20.0)
    assert (d3["antiguedad_min"], d3["velocidad_pct_h"]) == (None, None)


def test_el_bot_responde_aunque_falle_el_modelo(bot, sesion, db, post, caplog):
    from tests.test_recoleccion import msg
    leer(db, 1, 95, "11:59")
    post.resultado = requests.ReadTimeout()
    with caplog.at_level(logging.WARNING):
        bot.procesar_update(msg("/ruta"))
    assert "(orden calculado sin IA)" in sesion.textos("sendMessage")[-1]
    assert db.contar("rutas") == 1 and "timeout" in caplog.text
