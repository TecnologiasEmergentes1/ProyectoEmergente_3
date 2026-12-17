"""Clasificación del nivel de llenado y detección de vaciado.

Reglas de negocio (contrato compartido con firmware y tests):
- verde:    0 a 69 %
- amarillo: 70 a 89 %
- rojo:     90 a 100 %
- vaciado:  el nivel bajó más de 40 puntos respecto de la lectura anterior
- vacío con orden pendiente: nivel <= 15 % también confirma vaciado
"""

# Estados posibles del basurero
VERDE = "verde"
AMARILLO = "amarillo"
ROJO = "rojo"

# Umbrales de nivel (porcentaje)
UMBRAL_AMARILLO = 70
UMBRAL_ROJO = 90

# Reglas de vaciado
SALTO_VACIADO = 40  # caída brusca (puntos porcentuales) que indica vaciado
NIVEL_VACIO = 15    # nivel máximo para considerar "vacío" si hay orden pendiente

__all__ = [
    "VERDE",
    "AMARILLO",
    "ROJO",
    "UMBRAL_AMARILLO",
    "UMBRAL_ROJO",
    "SALTO_VACIADO",
    "NIVEL_VACIO",
    "estado_de",
    "es_vaciado",
]


def estado_de(nivel_pct: float) -> str:
    """Devuelve el estado (verde/amarillo/rojo) para un nivel en porcentaje."""
    if nivel_pct >= UMBRAL_ROJO:
        return ROJO
    if nivel_pct >= UMBRAL_AMARILLO:
        return AMARILLO
    return VERDE


def es_vaciado(nivel_previo: float | None, nivel_actual: float) -> bool:
    """Indica si la caída de nivel corresponde a un vaciado.

    Se considera vaciado cuando hay una lectura previa y el nivel bajó más de
    SALTO_VACIADO puntos (40) respecto de esa lectura.
    """
    if nivel_previo is None:
        return False
    return (nivel_previo - nivel_actual) > SALTO_VACIADO
