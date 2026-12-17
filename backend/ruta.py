"""Geometría de la ruta del camión (simulada).

Distancias en línea recta (Haversine), sin consultar redes externas.
Un punto es una tupla (lat, lon). La ruta va siempre de una entrada a una salida.
"""

import math
from itertools import permutations

RADIO_TIERRA_KM = 6371.0
MAX_PARADAS_EXACTO = 8  # hasta aquí se prueban todas las permutaciones
_EPS = 1e-9  # una mejora menor es ruido de redondeo


def haversine_km(punto_a: tuple[float, float], punto_b: tuple[float, float]) -> float:
    """Distancia aproximada en kilómetros entre dos puntos (lat, lon)."""
    lat1, lon1, lat2, lon2 = map(math.radians, (*punto_a, *punto_b))
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * RADIO_TIERRA_KM * math.asin(math.sqrt(h))


def longitud_km(puntos: list[tuple[float, float]]) -> float:
    """Suma las distancias entre puntos consecutivos."""
    return sum(haversine_km(inicio, fin) for inicio, fin in zip(puntos, puntos[1:]))


def _longitud_recorrido(entrada, salida, paradas: list[tuple[float, float]], indices) -> float:
    recorrido = [entrada, *(paradas[i] for i in indices), salida]
    return longitud_km(recorrido)


def _orden_exacta(entrada, salida, paradas: list[tuple[float, float]]) -> list[int]:
    """Prueba todas las permutaciones (óptimo para pocas paradas)."""
    mejor_orden: list[int] = []
    mejor_km = math.inf
    for candidato in permutations(range(len(paradas))):
        km = _longitud_recorrido(entrada, salida, paradas, candidato)
        if km < mejor_km - _EPS:
            mejor_orden = list(candidato)
            mejor_km = km
    return mejor_orden


def _orden_aproximado(entrada, salida, paradas: list[tuple[float, float]]) -> list[int]:
    """Heurística: vecino más cercano + mejora local 2-opt."""
    pendientes = list(range(len(paradas)))
    orden: list[int] = []
    actual = entrada

    while pendientes:
        siguiente = min(pendientes, key=lambda idx: haversine_km(actual, paradas[idx]))
        pendientes.remove(siguiente)
        orden.append(siguiente)
        actual = paradas[siguiente]

    km = _longitud_recorrido(entrada, salida, paradas, orden)
    mejorado = True
    while mejorado:
        mejorado = False
        for i in range(len(orden) - 1):
            for j in range(i + 1, len(orden)):
                candidato = orden[:i] + orden[i : j + 1][::-1] + orden[j + 1 :]
                km_candidato = _longitud_recorrido(entrada, salida, paradas, candidato)
                if km_candidato < km - _EPS:
                    orden, km, mejorado = candidato, km_candidato, True
    return orden


def ordenar(entrada, salida, paradas: list[tuple[float, float]]) -> list[int]:
    """Devuelve los índices de paradas en el orden de visita más corto.

    - Con MAX_PARADAS_EXACTO o menos: búsqueda exacta.
    - Con más: vecino más cercano + mejora 2-opt.
    """
    if len(paradas) <= MAX_PARADAS_EXACTO:
        return _orden_exacta(entrada, salida, paradas)
    return _orden_aproximado(entrada, salida, paradas)


def desvio_km(recorrido: list[tuple[float, float]], punto) -> float:
    """Kilómetros extra al insertar `punto` en la mejor posición del recorrido.

    El recorrido debe incluir entrada y salida.
    """
    return min(
        haversine_km(inicio, punto) + haversine_km(punto, fin) - haversine_km(inicio, fin)
        for inicio, fin in zip(recorrido, recorrido[1:])
    )
