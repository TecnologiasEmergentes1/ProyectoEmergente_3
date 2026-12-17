"""Validación de mensajes MQTT.

Este módulo no depende de red ni de base de datos: recibe el payload crudo y
aplica las reglas del contrato. Si la lectura es válida devuelve una `Lectura`;
si no, lanza `ErrorValidacion` (o `Duplicado` para el caso especial de ts+id).
"""

import json
import math
import os
import re
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from typing import Callable

# Configuración por defecto del contrato MQTT
PREFIJO_MQTT_POR_DEFECTO = "ciudadlimpia"
MARGEN_DISTANCIA_CM = 5


class ErrorValidacion(Exception):
    """La lectura no cumple el contrato (cuenta para falla de sensor)."""


class Duplicado(ErrorValidacion):
    """Mismo basurero y mismo timestamp: se descarta sin contar como falla."""


@dataclass(frozen=True)
class Lectura:
    """Lectura validada y lista para guardar/procesar."""

    basurero_id: int
    nivel_pct: float
    distancia_cm: float
    bateria_v: float
    ts: str


def prefijo_mqtt() -> str:
    """Prefijo MQTT configurable por entorno (por defecto 'ciudadlimpia')."""
    prefijo = os.getenv("MQTT_PREFIJO", PREFIJO_MQTT_POR_DEFECTO).strip()
    return prefijo or PREFIJO_MQTT_POR_DEFECTO


@lru_cache(maxsize=None)
def _patron_topico(prefijo: str) -> re.Pattern[str]:
    """Compila (y cachea) el patrón de tópico para un prefijo dado."""
    return re.compile(rf"^{re.escape(prefijo)}/basurero/(\d+)/nivel$")


# Compatibilidad: patrón por defecto precalculado.
_TOPICO = _patron_topico(PREFIJO_MQTT_POR_DEFECTO)


def id_desde_topico(topico: str, prefijo: str | None = None) -> int | None:
    """Extrae el id del basurero desde el tópico MQTT.

    Devuelve None si el tópico no coincide con el formato esperado.
    """
    patron = _patron_topico(prefijo or prefijo_mqtt())
    coincidencia = patron.match(topico)
    if coincidencia is None:
        return None
    return int(coincidencia.group(1))


def _cargar_json(crudo: bytes | str) -> dict:
    try:
        datos = json.loads(crudo)
    except (ValueError, TypeError) as exc:
        raise ErrorValidacion(f"JSON mal formado: {exc}") from None
    if not isinstance(datos, dict):
        raise ErrorValidacion("el JSON no es un objeto")
    return datos


def _leer_numero(datos: dict, campo: str) -> float:
    valor = datos.get(campo)
    es_numero = isinstance(valor, (int, float)) and not isinstance(valor, bool)
    if not es_numero or not math.isfinite(valor):
        raise ErrorValidacion(f"campo '{campo}' ausente o no numérico")
    return float(valor)


def _leer_id(datos: dict) -> int:
    valor = datos.get("id")
    if isinstance(valor, bool) or not isinstance(valor, int):
        raise ErrorValidacion("campo 'id' ausente o no entero")
    return valor


def _leer_ts(datos: dict) -> str:
    valor = datos.get("ts")
    if not isinstance(valor, str):
        raise ErrorValidacion("campo 'ts' ausente")
    try:
        datetime.fromisoformat(valor)
    except ValueError:
        raise ErrorValidacion(f"ts no es ISO 8601: {valor!r}") from None
    return valor


def _validar_rangos(nivel: float, distancia: float, altura_cm: float) -> None:
    if not 0 <= nivel <= 100:
        raise ErrorValidacion(f"nivel_pct fuera de rango: {nivel}")
    if distancia < 0:
        raise ErrorValidacion(f"distancia_cm negativa: {distancia}")
    limite_distancia = altura_cm + MARGEN_DISTANCIA_CM
    if distancia > limite_distancia:
        raise ErrorValidacion(
            f"distancia_cm {distancia} mayor que altura {altura_cm} + "
            f"{MARGEN_DISTANCIA_CM}"
        )


def validar_lectura(
    crudo: bytes | str,
    altura_cm: float,
    id_topico: int | None = None,
    ya_existe: Callable[[int, str], bool] | None = None,
) -> Lectura:
    """Valida un mensaje MQTT y devuelve una Lectura.

    Lanza:
    - Duplicado: si ya existe una lectura con el mismo (id, ts).
    - ErrorValidacion: si el mensaje no cumple el contrato.
    """
    datos = _cargar_json(crudo)

    basurero_id = _leer_id(datos)
    if id_topico is not None and basurero_id != id_topico:
        raise ErrorValidacion(f"id {basurero_id} no coincide con el tema ({id_topico})")

    nivel = _leer_numero(datos, "nivel_pct")
    distancia = _leer_numero(datos, "distancia_cm")
    bateria = _leer_numero(datos, "bateria_v")
    ts = _leer_ts(datos)

    _validar_rangos(nivel, distancia, altura_cm)

    if ya_existe is not None and ya_existe(basurero_id, ts):
        raise Duplicado(f"lectura duplicada ({basurero_id}, {ts})")

    return Lectura(
        basurero_id=basurero_id,
        nivel_pct=nivel,
        distancia_cm=distancia,
        bateria_v=bateria,
        ts=ts,
    )
