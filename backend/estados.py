"""Clasificación del nivel de llenado y detección de vaciado."""
VERDE, AMARILLO, ROJO = "verde", "amarillo", "rojo"
UMBRAL_AMARILLO = 70
UMBRAL_ROJO = 90
SALTO_VACIADO = 40  # puntos de caída brusca que se interpretan como vaciado


def estado_de(nivel_pct: float) -> str:
    if nivel_pct >= UMBRAL_ROJO:
        return ROJO
    if nivel_pct >= UMBRAL_AMARILLO:
        return AMARILLO
    return VERDE


def es_vaciado(nivel_previo: float | None, nivel_actual: float) -> bool:
    """True si el nivel bajó MÁS de 40 puntos respecto a la lectura anterior."""
    return nivel_previo is not None and (nivel_previo - nivel_actual) > SALTO_VACIADO
