"""Datos de los basureros calculados a partir de la BD. Solo lee."""
import logging
import os
from datetime import datetime, timedelta, timezone

from backend import estados, prediccion

log = logging.getLogger("datos")

VENTANA_VELOCIDAD = timedelta(minutes=60)
MIN_LECTURAS_POR_DEFECTO = 3


def fecha(ts: str) -> datetime:
    """ts ISO 8601 a datetime con zona; sin zona se asume UTC."""
    f = datetime.fromisoformat(ts)
    return f if f.tzinfo else f.replace(tzinfo=timezone.utc)


def _min_lecturas() -> int:
    crudo = os.getenv("PREDICCION_MIN_LECTURAS", "").strip()
    if not crudo:
        return MIN_LECTURAS_POR_DEFECTO
    if crudo.isdecimal() and int(crudo) >= 2:  # con una sola no hay velocidad
        return int(crudo)
    log.warning("PREDICCION_MIN_LECTURAS inválido; se usa %s",
                MIN_LECTURAS_POR_DEFECTO)
    return MIN_LECTURAS_POR_DEFECTO


def velocidad(lecturas: list[tuple[float, str]]) -> float | None:
    """Puntos de llenado por hora desde el último vaciado, mirando como mucho
    VENTANA_VELOCIDAD. lecturas: (nivel, ts) de la más nueva a la más vieja.
    None con menos de PREDICCION_MIN_LECTURAS lecturas en ese tramo."""
    if not lecturas:
        return None
    nivel_final, ts_final = lecturas[0]
    fin = fecha(ts_final)
    nivel_inicial, inicio, cuantas = nivel_final, fin, 1
    for nivel, ts in lecturas[1:]:
        f = fecha(ts)
        if fin - f > VENTANA_VELOCIDAD or estados.es_vaciado(nivel, nivel_inicial):
            break
        nivel_inicial, inicio, cuantas = nivel, f, cuantas + 1
    segundos = (fin - inicio).total_seconds()
    if cuantas < _min_lecturas() or segundos <= 0:
        return None
    return round((nivel_final - nivel_inicial) * 3600 / segundos, 1)


def pronostico_de(db, bid: int, nivel_pct: float | None,
                  ahora: datetime) -> str | None:
    """Texto del pronóstico de un basurero (ver backend/prediccion.py)."""
    return prediccion.texto_pronostico(
        nivel_pct, velocidad(db.lecturas_recientes(bid)), ahora)


def basureros(db, ahora: datetime) -> list[dict]:
    """Entrada de agente.proponer_ruta (el formato está en su docstring)."""
    def minutos_desde(ts: str) -> int:
        return max(0, int((ahora - fecha(ts)).total_seconds() // 60))

    filas = []
    for b, nivel, ts in db.ultimas_lecturas():
        desde = db.inicio_racha(b.id, estados.UMBRAL_ROJO)
        ritmo = velocidad(db.lecturas_recientes(b.id))
        filas.append({
            "id": b.id, "nombre": b.nombre, "lat": b.lat, "lon": b.lon,
            "nivel_pct": nivel, "bateria_v": db.ultima_bateria(b.id),
            "minutos_en_rojo": 0 if desde is None else minutos_desde(desde),
            "pendiente": db.asignacion_pendiente(b.id) is not None,
            "antiguedad_min": None if ts is None else minutos_desde(ts),
            "velocidad_pct_h": ritmo,
            "pronostico": prediccion.texto_pronostico(nivel, ritmo, ahora)})
    return filas
