"""/pregunta con herramientas. requests.post siempre es simulado: sin red."""
import json
import logging
import threading

import pytest
import requests

from backend import preguntas
from backend.bot import COMANDOS, SOLO_SUPERVISOR
from tests.test_recoleccion import (ALERTAS, CUADRILLA, bot,  # noqa: F401
                                    boton, leer_nivel, msg, publicados, sesion, tg)

CLAVE = "clave-secreta"
NOMBRES = ["estado_basureros", "detalle_basurero", "ruta_actual", "simular_ruta"]


class Respuesta:
    def __init__(self, mensaje=None, status=200, texto=""):
        self.status_code, self.text = status, texto
        self.cuerpo = {"choices": [{"message": mensaje}]}

    def json(self):
        return self.cuerpo


def final(texto="El #1 está en 95 %."):
    return Respuesta({"role": "assistant", "content": texto})


def pide(nombre, argumentos="{}", id="c1"):
    return Respuesta({"role": "assistant", "content": None, "tool_calls": [{
        "id": id, "type": "function",
        "function": {"name": nombre, "arguments": argumentos}}]})


class PostFalso:
    """Devuelve las respuestas en orden; la última se repite."""

    def __init__(self):
        self.llamadas, self.respuestas = [], [final()]

    def __call__(self, url, **kw):
        self.llamadas.append((url, kw))
        r = (self.respuestas.pop(0) if len(self.respuestas) > 1
             else self.respuestas[0])
        if isinstance(r, Exception):
            raise r
        return r

    def resultado(self, llamada=-1):
        """Contenido de la última respuesta de herramienta enviada al modelo."""
        mensaje = self.llamadas[llamada][1]["json"]["messages"][-1]
        assert mensaje["role"] == "tool"
        return json.loads(mensaje["content"])


@pytest.fixture
def post(monkeypatch):
    falso = PostFalso()
    monkeypatch.setattr(preguntas.requests, "post", falso)
    monkeypatch.setenv("LLM_API_KEY", CLAVE)
    monkeypatch.setenv("LLM_BASE_URL", "https://llm.invalid/v1/")
    monkeypatch.setenv("LLM_MODEL", "modelo-x")
    return falso


def preguntar(bot, sesion, texto="/pregunta ¿cómo va todo?", chat=ALERTAS):
    sesion.llamadas.clear()
    bot.procesar_update(msg(texto, chat=chat))
    bot.esperar_preguntas()
    return sesion.textos()[-1]


def test_una_herramienta_y_luego_la_respuesta(bot, sesion, motor, db, post):
    leer_nivel(motor, db, 95)
    post.respuestas = [pide("estado_basureros"), final()]
    assert preguntar(bot, sesion) == "El #1 está en 95 %."
    assert len(post.llamadas) == 2
    url, kw = post.llamadas[0]
    assert url == "https://llm.invalid/v1/chat/completions"
    assert kw["headers"] == {"Authorization": f"Bearer {CLAVE}"}
    assert kw["json"]["model"] == "modelo-x" and 0 < kw["timeout"] <= 15
    assert [h["function"]["name"] for h in kw["json"]["tools"]] == NOMBRES
    sistema, usuario = kw["json"]["messages"]
    assert "no podés aprobar" in sistema["content"].lower()
    assert usuario == {"role": "user", "content": "¿cómo va todo?"}
    b1 = post.resultado()["basureros"][0]
    assert (b1["id"], b1["nivel_pct"], b1["color"]) == (1, 95, "rojo")
    assert b1["asignacion_pendiente"] is False and b1["antiguedad_lectura_min"] == 0
    asistente = post.llamadas[1][1]["json"]["messages"][-2]
    assert asistente["tool_calls"][0]["id"] == "c1"


def test_herramienta_inexistente(bot, sesion, post):
    post.respuestas = [pide("aprobar_ruta", '{"id": 1}'), final("No puedo.")]
    assert preguntar(bot, sesion) == "No puedo."
    assert "no existe la herramienta" in post.resultado()["error"]


@pytest.mark.parametrize("nombre, argumentos, error", [
    ("detalle_basurero", '{"id": "1"}', "entero"),
    ("detalle_basurero", '{"id": true}', "entero"),
    ("detalle_basurero", '{"id": 1.5}', "entero"),
    ("detalle_basurero", "{}", "se esperan"),
    ("detalle_basurero", '{"id": 1, "borrar": 1}', "se esperan"),
    ("detalle_basurero", "[1]", "se esperan"),
    ("detalle_basurero", "no es json", "JSON"),
    ("detalle_basurero", '{"id": 99}', "no existe el basurero"),
    ("estado_basureros", '{"id": 1}', "se esperan"),
])
def test_argumentos_invalidos(bot, sesion, post, nombre, argumentos, error):
    post.respuestas = [pide(nombre, argumentos), final("ok")]
    assert preguntar(bot, sesion) == "ok"
    assert error in post.resultado()["error"]


def test_maximo_de_iteraciones(bot, sesion, post):
    post.respuestas = [pide("estado_basureros")]
    texto = preguntar(bot, sesion)
    assert len(post.llamadas) == 4
    assert texto.startswith(preguntas.NO_PUDO) and "demasiadas consultas" in texto


@pytest.mark.parametrize("variable", ["LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"])
def test_sin_key_o_sin_configuracion(bot, sesion, post, monkeypatch, variable):
    monkeypatch.setenv(variable, "")
    assert preguntar(bot, sesion).startswith(preguntas.NO_PUDO)
    assert post.llamadas == []


@pytest.mark.parametrize("respuesta, motivo", [
    (Respuesta(status=429), "límite de uso"),
    (Respuesta(status=400, texto=f"tools not supported {CLAVE}"), "herramientas"),
    (Respuesta(status=500), "HTTP 500"),
    (Respuesta(None), "respuesta inválida"),
    (Respuesta({"content": " "}), "respuesta vacía"),
    (Respuesta({"tool_calls": [{"sin": "id"}]}), "respuesta inválida"),
    (requests.ReadTimeout(), "tiempo agotado"),
    (requests.ConnectionError(), "error de red"),
])
def test_fallos_del_proveedor(bot, sesion, post, caplog, respuesta, motivo):
    post.respuestas = [respuesta]
    with caplog.at_level(logging.WARNING):
        texto = preguntar(bot, sesion)
    assert texto.startswith(preguntas.NO_PUDO) and motivo in texto
    assert motivo in caplog.text and CLAVE not in caplog.text + texto
    assert "Estado de los basureros" in preguntar(bot, sesion, "/estado")


def test_el_limite_total_corta_una_llamada_colgada(bot, sesion, post, monkeypatch):
    suelta = threading.Event()
    monkeypatch.setattr(preguntas, "LIMITE_TOTAL_S", 0.2)
    monkeypatch.setattr(preguntas.requests, "post", lambda *a, **k: suelta.wait(10))
    try:
        assert "tiempo agotado" in preguntar(bot, sesion)
    finally:
        suelta.set()


def test_la_respuesta_se_limita_a_seis_lineas(bot, sesion, post):
    post.respuestas = [final("1\n\n2\n3\n4\n5\n6\n7\n8")]
    assert preguntar(bot, sesion) == "1\n2\n3\n4\n5\n6"


def test_la_respuesta_va_sin_markdown(bot, sesion, post):
    post.respuestas = [final("## Estado\n**Parque La Leona** (#3): *lleno*.\n"
                             "* #1 al 95 %\n###\n# Fin")]
    assert preguntar(bot, sesion) == (
        "Estado\nParque La Leona (#3): lleno.\n#1 al 95 %\nFin")
    sistema = post.llamadas[0][1]["json"]["messages"][0]["content"]
    for pedido in ("texto plano", "sin Markdown", "sin asteriscos", "sin negritas",
                   "sin\nencabezados"):
        assert pedido in sistema


def test_solo_marcas_es_una_respuesta_vacia(bot, sesion, post):
    post.respuestas = [final("** **\n###")]
    assert "respuesta vacía" in preguntar(bot, sesion)


def test_rechazado_desde_la_cuadrilla(bot, sesion, post):
    assert preguntar(bot, sesion, chat=CUADRILLA) == SOLO_SUPERVISOR
    assert post.llamadas == []


def test_sin_texto_muestra_el_uso(bot, sesion, post):
    assert preguntar(bot, sesion, "/pregunta").startswith("Uso: /pregunta")
    assert post.llamadas == []


def test_una_a_la_vez_por_chat_sin_bloquear_el_bot(bot, sesion, motor, db, post,
                                                   monkeypatch):
    dentro, suelta = threading.Event(), threading.Event()

    def lento(url, **kw):
        dentro.set()
        suelta.wait(10)
        return final("listo")
    monkeypatch.setattr(preguntas.requests, "post", lento)
    leer_nivel(motor, db, 92)
    sesion.llamadas.clear()
    bot.procesar_update(msg("/pregunta uno"))
    assert dentro.wait(5)
    bot.procesar_update(msg("/pregunta dos"))
    assert "Todavía estoy" in sesion.textos()[-1]
    bot.procesar_update(boton())                        # los botones siguen vivos
    assert db.contar("asignaciones") == 1
    suelta.set()
    bot.esperar_preguntas()
    assert sesion.textos()[-1] == "listo"
    assert preguntar(bot, sesion, "/pregunta tres") == "listo"


def test_en_la_ayuda_y_en_los_comandos(bot):
    assert "pregunta" in [c for c, _ in COMANDOS] and "/pregunta" in bot.texto_ayuda()


# ---- las herramientas solo leen ----
def volcado(db):
    return list(db._con.iterdump()), db._con.total_changes


@pytest.fixture
def con_historia(motor, db):
    leer_nivel(motor, db, 95, 1)
    leer_nivel(motor, db, 5, 1)       # vaciado
    leer_nivel(motor, db, 92, 1)
    leer_nivel(motor, db, 93, 2)
    db.crear_ruta(motor.reloj().isoformat(), [2, 1], "resumen", ALERTAS,
                  {"colores": {}, "fuera": [{"id": 5, "motivo": "desvío"}]})


def test_ninguna_herramienta_modifica_la_base(con_historia, db, reloj, publicados):
    h = preguntas.Herramientas(db, reloj)
    antes = volcado(db)
    for nombre in NOMBRES:
        args = '{"id": 1}' if nombre == "detalle_basurero" else "{}"
        assert "error" not in h.ejecutar(nombre, args)
    assert volcado(db) == antes and publicados == []


def test_contenido_de_las_herramientas(con_historia, db, reloj):
    h = preguntas.Herramientas(db, reloj)
    detalle = h.detalle_basurero(1)
    assert [x["nivel_pct"] for x in detalle["ultimas_lecturas"]] == [92, 5, 95]
    assert detalle["vaciados"][0]["origen"] == "automatico"
    assert "rojo" in [a["tipo"] for a in detalle["alertas"]]
    ruta = h.ruta_actual()["ruta"]
    assert [p["id"] for p in ruta["paradas"]] == [2, 1]
    assert ruta["amarillos_fuera"] == [{"id": 5, "motivo": "desvío"}]
    assert sorted(p["id"] for p in h.simular_ruta()["paradas"]) == [1, 2]


def test_sin_rutas(db, reloj):
    assert preguntas.Herramientas(db, reloj).ruta_actual()["ruta"] is None


@pytest.mark.parametrize("metodo", [
    "crear_ruta", "decidir_ruta", "crear_asignacion", "cancelar_asignacion",
    "completar_asignacion", "guardar_lectura", "registrar_vaciado",
    "registrar_alerta", "sembrar", "_ejecutar", "_insertar", "_con"])
def test_las_herramientas_no_tienen_acceso_a_escribir(db, reloj, metodo):
    with pytest.raises(AttributeError):
        getattr(preguntas.Herramientas(db, reloj).db, metodo)
