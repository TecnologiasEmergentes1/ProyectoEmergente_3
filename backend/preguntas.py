"""Comando /pregunta: un modelo con herramientas de SOLO LECTURA (tool calling de un
API compatible con OpenAI). No puede aprobar, despachar ni modificar nada: las
herramientas reciben la BD envuelta en _SoloLectura y no tienen acceso al motor, a
Telegram ni a MQTT."""
import json
import logging
import os
import queue
import re
import threading
import time

import requests

from backend import agente, datos, estados
from backend.telegram import hora_local

log = logging.getLogger("preguntas")

MAX_ITERACIONES = 4  # llamadas al modelo por pregunta
LIMITE_TOTAL_S = 15.0
MAX_LINEAS = 6
MAX_CARACTERES = 1000
MAX_PREGUNTA = 500
NO_PUDO = "El agente no pudo responder ahora"

PROMPT_SISTEMA = """\
Sos un asistente que responde preguntas del supervisor sobre los basureros y sus
rutas de recolección. Respondé en español y en 6 líneas como máximo.
Respondé en texto plano: sin Markdown, sin asteriscos, sin negritas y sin
encabezados.
Usá solo datos obtenidos de las herramientas: no inventes nada; si no hay datos,
decilo. No podés aprobar, despachar ni modificar nada: si te lo piden, explicá que
eso lo hace el supervisor. Los niveles son porcentajes de llenado. No calcules ni
inventes velocidades de llenado ni tiempos: para decir cuándo se llena un basurero
usá solo el texto de su pronostico."""


def _herramienta(nombre, descripcion, propiedades=None):
    propiedades = propiedades or {}
    return {"type": "function", "function": {
        "name": nombre, "description": descripcion,
        "parameters": {"type": "object", "properties": propiedades,
                       "required": list(propiedades)}}}


HERRAMIENTAS = [
    _herramienta("estado_basureros",
                 "Todos los basureros: nivel, color, pronóstico de llenado, "
                 "antigüedad de la última lectura y si tienen una recolección "
                 "pendiente."),
    _herramienta("detalle_basurero",
                 "Últimas lecturas, vaciados y alertas recientes de un basurero.",
                 {"id": {"type": "integer", "description": "id del basurero"}}),
    _herramienta("ruta_actual",
                 "Última ruta propuesta: estado, paradas, amarillos que quedaron "
                 "fuera y el motivo."),
    _herramienta("simular_ruta",
                 "Calcula la ruta que saldría ahora, sin guardarla ni enviarla."),
]


class _SoloLectura:
    """Deja pasar únicamente las consultas de BaseDatos."""
    PERMITIDOS = frozenset({
        "ultimas_lecturas", "inicio_racha", "ultima_bateria", "asignacion_pendiente",
        "lecturas_recientes", "obtener_basurero", "vaciados_recientes",
        "alertas_recientes", "ultima_ruta"})

    def __init__(self, db):
        self._db = db

    def __getattr__(self, nombre):
        if nombre not in self.PERMITIDOS:
            raise AttributeError(f"solo lectura: {nombre} no está permitido")
        return getattr(self._db, nombre)


class Herramientas:
    def __init__(self, db, reloj):
        self.db = _SoloLectura(db)
        self.reloj = reloj

    def ejecutar(self, nombre: str, argumentos: str | None) -> dict:
        """Nunca lanza: los errores van en {"error": ...} para que el modelo siga."""
        esperados = {h["function"]["name"]: h["function"]["parameters"]["properties"]
                     for h in HERRAMIENTAS}
        if nombre not in esperados:
            return {"error": f"no existe la herramienta {nombre!r}"}
        try:
            args = json.loads(argumentos or "{}")
        except (ValueError, TypeError):
            return {"error": "los argumentos no son JSON válido"}
        if args is None:
            args = {}
        if not isinstance(args, dict) or set(args) != set(esperados[nombre]):
            return {"error": "argumentos inválidos; se esperan: "
                             f"{sorted(esperados[nombre]) or 'ninguno'}"}
        if "id" in args and type(args["id"]) is not int:
            return {"error": "id debe ser un número entero"}
        try:
            return getattr(self, nombre)(**args)
        except Exception:
            log.exception("Falló la herramienta %s", nombre)
            return {"error": "la herramienta falló"}

    def estado_basureros(self) -> dict:
        filas = []
        for b in datos.basureros(self.db, self.reloj()):
            nivel = b["nivel_pct"]
            filas.append({
                "id": b["id"], "nombre": b["nombre"], "nivel_pct": nivel,
                "color": None if nivel is None else estados.estado_de(nivel),
                "pronostico": b["pronostico"],
                "antiguedad_lectura_min": b["antiguedad_min"],
                "asignacion_pendiente": b["pendiente"]})
        return {"basureros": filas}

    def detalle_basurero(self, id: int) -> dict:
        basurero = self.db.obtener_basurero(id)
        if basurero is None:
            return {"error": f"no existe el basurero {id}"}
        return {
            "id": basurero.id, "nombre": basurero.nombre,
            "ultimas_lecturas": [
                {"nivel_pct": n, "hora": hora_local(ts)}
                for n, ts in self.db.lecturas_recientes(id, 10)],
            "vaciados": [{"hora": hora_local(ts), "origen": origen}
                         for ts, origen in self.db.vaciados_recientes(id, 5)],
            "alertas": [{"tipo": tipo, "nivel_pct": n, "hora": hora_local(ts)}
                        for tipo, n, ts in self.db.alertas_recientes(id, 5)]}

    def _paradas(self, orden: list[int]) -> list[dict]:
        paradas = []
        for bid in orden:
            b = self.db.obtener_basurero(bid)
            paradas.append({"id": bid, "nombre": b.nombre if b else None})
        return paradas

    def ruta_actual(self) -> dict:
        ruta = self.db.ultima_ruta()
        if ruta is None:
            return {"ruta": None, "nota": "todavía no se propuso ninguna ruta"}
        detalle = json.loads(ruta.detalle_json or "{}")
        return {"ruta": {
            "id": ruta.id, "propuesta_el": hora_local(ruta.ts_propuesta),
            "estado": ruta.estado, "paradas": self._paradas(json.loads(ruta.orden_json)),
            # None: ruta anterior a que se guardara este dato
            "amarillos_fuera": detalle.get("fuera"), "resumen": ruta.resumen}}

    def simular_ruta(self) -> dict:
        r = agente.proponer_ruta(datos.basureros(self.db, self.reloj()), con_ia=False)
        return {"paradas": [{**p, "tipo": r["tipos"].get(p["id"])}
                            for p in self._paradas(r["orden"])],
                "distancia_km": r["distancia_km"], "amarillos_fuera": r["fuera"],
                "nota": "simulación: no se guardó ni se envió"}


class _Fallo(Exception):
    """motivo: lo corto, para el usuario. detalle: para el log."""

    def __init__(self, motivo: str, detalle: str = ""):
        super().__init__(motivo)
        self.motivo, self.detalle = motivo, detalle


def _post_con_limite(url: str, segundos: float, **kw):
    """requests limita cada lectura, no el total: se espera en otro hilo para
    cumplir el plazo de verdad."""
    salida: queue.Queue = queue.Queue()

    def pedir():
        try:
            salida.put((requests.post(url, timeout=segundos, **kw), None))
        except Exception as e:
            salida.put((None, e))

    threading.Thread(target=pedir, daemon=True).start()
    try:
        r, error = salida.get(timeout=segundos)
    except queue.Empty:
        raise _Fallo("tiempo agotado") from None
    if isinstance(error, requests.Timeout):
        raise _Fallo("tiempo agotado")
    if error is not None:
        raise _Fallo("error de red", type(error).__name__)
    return r


def _pedir(url, clave, modelo, mensajes, segundos) -> dict:
    """El mensaje del asistente, o _Fallo."""
    r = _post_con_limite(
        f"{url}/chat/completions", segundos,
        headers={"Authorization": f"Bearer {clave}"},
        # Copia de la lista: el hilo del POST no debe ver cambios posteriores.
        json={"model": modelo, "temperature": 0, "messages": list(mensajes),
              "tools": HERRAMIENTAS, "tool_choice": "auto"})
    if r.status_code != 200:
        cuerpo = str(getattr(r, "text", "")).replace(clave, "***")[:300]
        detalle = f"HTTP {r.status_code}: {cuerpo}"
        if r.status_code == 429:
            raise _Fallo("límite de uso del proveedor", detalle)
        if r.status_code in (400, 404, 422):
            raise _Fallo("el proveedor rechazó la consulta; quizá el modelo no "
                         "soporte herramientas", detalle)
        raise _Fallo(f"error del proveedor, HTTP {r.status_code}", detalle)
    try:
        mensaje = r.json()["choices"][0]["message"]
        if not isinstance(mensaje, dict):
            raise TypeError
    except (ValueError, KeyError, IndexError, TypeError):
        raise _Fallo("respuesta inválida del proveedor") from None
    return mensaje


def _texto_plano(texto: str) -> str:
    """Quita el Markdown que Telegram mostraría literal: asteriscos y # sueltos.
    Los ids como #3 se conservan."""
    return re.sub(r"\*|#+(?![#\d])", "", texto)


def _conversar(pregunta: str, herramientas: Herramientas) -> str:
    clave = os.getenv("LLM_API_KEY", "").strip()
    url = os.getenv("LLM_BASE_URL", "").strip().rstrip("/")
    modelo = os.getenv("LLM_MODEL", "").strip()
    if not clave:
        raise _Fallo("falta la API key", "LLM_API_KEY vacía")
    if not url or not modelo:
        raise _Fallo("falta configurar el modelo", "LLM_BASE_URL o LLM_MODEL vacío")
    limite = time.monotonic() + LIMITE_TOTAL_S
    mensajes = [{"role": "system", "content": PROMPT_SISTEMA},
                {"role": "user", "content": pregunta[:MAX_PREGUNTA]}]
    for _ in range(MAX_ITERACIONES):
        resta = limite - time.monotonic()
        if resta <= 0:
            raise _Fallo("tiempo agotado")
        mensaje = _pedir(url, clave, modelo, mensajes, resta)
        llamadas = mensaje.get("tool_calls")
        if not llamadas:
            texto = mensaje.get("content")
            if not isinstance(texto, str):
                raise _Fallo("respuesta vacía del proveedor")
            lineas = [li.strip() for li in _texto_plano(texto).splitlines()
                      if li.strip()]
            if not lineas:
                raise _Fallo("respuesta vacía del proveedor")
            return "\n".join(lineas[:MAX_LINEAS])[:MAX_CARACTERES]
        try:
            resultados = [{
                "role": "tool", "tool_call_id": ll["id"],
                "content": json.dumps(herramientas.ejecutar(
                    ll["function"]["name"], ll["function"].get("arguments")),
                    ensure_ascii=False)} for ll in llamadas]
        except (KeyError, TypeError, AttributeError):
            raise _Fallo("respuesta inválida del proveedor") from None
        # Las llamadas se devuelven tal cual: hay proveedores que exigen sus campos.
        mensajes += [{"role": "assistant", "content": mensaje.get("content") or "",
                      "tool_calls": llamadas}, *resultados]
    raise _Fallo("demasiadas consultas seguidas",
                 f"sin respuesta final tras {MAX_ITERACIONES} llamadas")


def responder(pregunta: str, db, reloj) -> str:
    """Respuesta para el chat. Nunca lanza."""
    try:
        return _conversar(pregunta, Herramientas(db, reloj))
    except _Fallo as e:
        log.warning("/pregunta sin respuesta: %s. %s", e.motivo, e.detalle)
        return f"{NO_PUDO} ({e.motivo})."
    except Exception as e:  # solo el tipo: el texto podría incluir la key
        log.error("/pregunta: error inesperado (%s)", type(e).__name__)
        return f"{NO_PUDO} (error interno)."
