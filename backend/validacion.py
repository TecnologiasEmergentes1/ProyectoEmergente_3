"""Validación de mensajes MQTT. Sin dependencias de red ni de base de datos."""
import json
import math
import os
import re
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from typing import Callable

PREFIJO_MQTT_POR_DEFECTO = "ciudadlimpia"
MARGEN_DISTANCIA_CM = 5


def prefijo_mqtt() -> str:
    """Prefijo MQTT configurable por entorno (por defecto 'ciudadlimpia')."""
    p = os.getenv("MQTT_PREFIJO", PREFIJO_MQTT_POR_DEFECTO).strip()
    return p or PREFIJO_MQTT_POR_DEFECTO


@lru_cache(maxsize=None)
def _patron_topico(prefijo: str) -> re.Pattern[str]:
    return re.compile(rf"^{re.escape(prefijo)}/basurero/(\d+)/nivel$")


# Compatibilidad: patrón por defecto.
_TOPICO = _patron_topico(PREFIJO_MQTT_POR_DEFECTO)


class ErrorValidacion(Exception):
    """Lectura inválida (cuenta para la detección de sensor con falla)."""


class Duplicado(ErrorValidacion):
    """Mismo basurero y mismo ts. Se descarta pero NO indica falla del sensor."""


@dataclass(frozen=True)
class Lectura:
    basurero_id: int
    nivel_pct: float
    distancia_cm: float
    bateria_v: float
    ts: str


def id_desde_topico(topico: str, prefijo: str | None = None) -> int | None:
    m = _patron_topico(prefijo or prefijo_mqtt()).match(topico)
    return int(m.group(1)) if m else None


def _numero(datos: dict, campo: str) -> float:
    v = datos.get(campo)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ErrorValidacion(f"campo '{campo}' ausente o no numérico")
    return float(v)


def validar_lectura(
    crudo: bytes | str,
    altura_cm: float,
    id_topico: int | None = None,
    ya_existe: Callable[[int, str], bool] | None = None,
) -> Lectura:
    """Devuelve la Lectura o lanza ErrorValidacion / Duplicado."""
    try:
        datos = json.loads(crudo)
    except (ValueError, TypeError) as e:
        raise ErrorValidacion(f"JSON mal formado: {e}") from None
    if not isinstance(datos, dict):
        raise ErrorValidacion("el JSON no es un objeto")

    bid = datos.get("id")
    if isinstance(bid, bool) or not isinstance(bid, int):
        raise ErrorValidacion("campo 'id' ausente o no entero")
    if id_topico is not None and bid != id_topico:
        raise ErrorValidacion(f"id {bid} no coincide con el tema ({id_topico})")

    nivel = _numero(datos, "nivel_pct")
    distancia = _numero(datos, "distancia_cm")
    bateria = _numero(datos, "bateria_v")

    ts = datos.get("ts")
    if not isinstance(ts, str):
        raise ErrorValidacion("campo 'ts' ausente")
    try:
        datetime.fromisoformat(ts)
    except ValueError:
        raise ErrorValidacion(f"ts no es ISO 8601: {ts!r}") from None

    if not 0 <= nivel <= 100:
        raise ErrorValidacion(f"nivel_pct fuera de rango: {nivel}")
    if distancia < 0:
        raise ErrorValidacion(f"distancia_cm negativa: {distancia}")
    if distancia > altura_cm + MARGEN_DISTANCIA_CM:
        raise ErrorValidacion(
            f"distancia_cm {distancia} mayor que altura {altura_cm} + "
            f"{MARGEN_DISTANCIA_CM}")
    if ya_existe is not None and ya_existe(bid, ts):
        raise Duplicado(f"lectura duplicada ({bid}, {ts})")

    return Lectura(bid, nivel, distancia, bateria, ts)
