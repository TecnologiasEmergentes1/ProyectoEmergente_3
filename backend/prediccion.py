"""Cuánto falta para que un basurero llegue a 100 %. Funciones puras: sin BD ni red."""
from datetime import datetime, timedelta

from backend.telegram import HONDURAS, hora_corta

VELOCIDAD_MINIMA = 0.5  # puntos por hora; por debajo no hay llenado notable
LLENO = "lleno"
SIN_LLENADO = "sin llenado notable"


def horas_hasta_lleno(nivel_pct: float | None, velocidad: float | None) -> float | None:
    """(100 - nivel) / velocidad. 0.0 si ya está lleno; None si no hay nivel o no
    hay llenado notable."""
    if nivel_pct is None:
        return None
    if nivel_pct >= 100:
        return 0.0
    if velocidad is None or velocidad < VELOCIDAD_MINIMA:
        return None
    return (100 - nivel_pct) / velocidad


def texto_prediccion(nivel_pct: float | None, velocidad: float | None,
                     ahora: datetime) -> str | None:
    """'se llena en ~3 h (16:30)', 'lleno' o 'sin llenado notable'; None sin
    lecturas. La hora es la de Honduras y lleva la fecha si no es de hoy."""
    if nivel_pct is None:
        return None
    if nivel_pct >= 100:
        return LLENO
    horas = horas_hasta_lleno(nivel_pct, velocidad)
    if horas is None:
        return SIN_LLENADO
    minutos = max(1, int(horas * 60 + 0.5))
    falta = f"{minutos} min" if minutos < 60 else f"{int(horas + 0.5)} h"
    cuando = ahora + timedelta(hours=horas)
    hora = hora_corta(cuando)
    dia = cuando.astimezone(HONDURAS)
    if dia.date() != ahora.astimezone(HONDURAS).date():
        hora = f"{dia:%d/%m} {hora}"
    return f"se llena en ~{falta} ({hora})"
