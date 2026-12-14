"""Cuánto falta para que un basurero llegue a 100 %. Funciones puras: sin BD ni red."""
from datetime import datetime, timedelta

from backend.telegram import HONDURAS, hora_corta

VELOCIDAD_MINIMA = 0.5  # puntos por hora; por debajo no hay llenado notable
VELOCIDAD_MUY_RAPIDA = 100  # puntos por hora
NIVEL_LLENO = 98
HORAS_MAXIMAS = 48
LLENO = "ya está lleno"
POCOS_DATOS = "calculando (pocos datos)"
SIN_LLENADO = "sin llenado notable"
MUY_RAPIDO = "llenado muy rápido"


def horas_hasta_lleno(nivel_pct: float | None, velocidad: float | None) -> float | None:
    """(100 - nivel) / velocidad. 0.0 si ya está lleno; None si no hay nivel, no
    se conoce la velocidad o no hay llenado notable."""
    if nivel_pct is None:
        return None
    if nivel_pct >= NIVEL_LLENO:
        return 0.0
    if velocidad is None or velocidad < VELOCIDAD_MINIMA:
        return None
    return (100 - nivel_pct) / velocidad


def texto_pronostico(nivel_pct: float | None, velocidad: float | None,
                     ahora: datetime) -> str | None:
    """Pronóstico de llenado, el mismo para mensajes e IA. velocidad None: todavía
    no hay datos suficientes. None si no hay lecturas. La hora de llegada es la de
    Honduras y lleva la fecha si no es hoy."""
    if nivel_pct is None:
        return None
    if nivel_pct >= NIVEL_LLENO:
        return LLENO
    if velocidad is None:
        return POCOS_DATOS
    horas = horas_hasta_lleno(nivel_pct, velocidad)
    if horas is None:
        return SIN_LLENADO
    minutos = horas * 60
    if horas > HORAS_MAXIMAS:
        falta = "en más de 2 días"
    elif minutos < 1:
        falta = "en menos de 1 min"
    elif int(minutos + 0.5) < 60:
        falta = f"en ~{int(minutos + 0.5)} min"
    else:
        falta = f"en ~{int(horas + 0.5)} h"
    cuando = ahora + timedelta(hours=horas)
    hora = hora_corta(cuando)
    dia = cuando.astimezone(HONDURAS)
    if dia.date() != ahora.astimezone(HONDURAS).date():
        hora = f"{dia:%d/%m} {hora}"
    texto = f"se llena {falta} ({hora})"
    if velocidad > VELOCIDAD_MUY_RAPIDA:
        texto = f"{MUY_RAPIDO}: {texto}"
    return texto
