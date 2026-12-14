"""Datos de los basureros calculados a partir de la BD. Solo lee."""
from datetime import datetime, timedelta, timezone

from backend import estados, prediccion

VENTANA_VELOCIDAD = timedelta(minutes=60)
TRAMO_MINIMO_S = 60  # con menos tiempo entre lecturas la velocidad es puro ruido


def fecha(ts: str) -> datetime:
    """ts ISO 8601 a datetime con zona; sin zona se asume UTC."""
    f = datetime.fromisoformat(ts)
    return f if f.tzinfo else f.replace(tzinfo=timezone.utc)


def velocidad(lecturas: list[tuple[float, str]]) -> float | None:
    """Puntos de llenado por hora desde el último vaciado, mirando como mucho
    VENTANA_VELOCIDAD. lecturas: (nivel, ts) de la más nueva a la más vieja."""
    if not lecturas:
        return None
    nivel_final, ts_final = lecturas[0]
    fin = fecha(ts_final)
    nivel_inicial, inicio = nivel_final, fin
    for nivel, ts in lecturas[1:]:
        f = fecha(ts)
        if fin - f > VENTANA_VELOCIDAD or estados.es_vaciado(nivel, nivel_inicial):
            break
        nivel_inicial, inicio = nivel, f
    segundos = (fin - inicio).total_seconds()
    if segundos < TRAMO_MINIMO_S:
        return None
    return round((nivel_final - nivel_inicial) * 3600 / segundos, 1)


def prediccion_de(db, bid: int, nivel_pct: float | None, ahora: datetime) -> str | None:
    """Texto de predicción de un basurero (ver backend/prediccion.py)."""
    return prediccion.texto_prediccion(
        nivel_pct, velocidad(db.lecturas_recientes(bid)), ahora)


def basureros(db, ahora: datetime) -> list[dict]:
    """Entrada de agente.proponer_ruta (el formato está en su docstring)."""
    def minutos_desde(ts: str) -> int:
        return max(0, int((ahora - fecha(ts)).total_seconds() // 60))

    filas = []
    for b, nivel, ts in db.ultimas_lecturas():
        desde = db.inicio_racha(b.id, estados.UMBRAL_ROJO)
        filas.append({
            "id": b.id, "nombre": b.nombre, "lat": b.lat, "lon": b.lon,
            "nivel_pct": nivel, "bateria_v": db.ultima_bateria(b.id),
            "minutos_en_rojo": 0 if desde is None else minutos_desde(desde),
            "pendiente": db.asignacion_pendiente(b.id) is not None,
            "antiguedad_min": None if ts is None else minutos_desde(ts),
            "velocidad_pct_h": velocidad(db.lecturas_recientes(b.id))})
    return filas
