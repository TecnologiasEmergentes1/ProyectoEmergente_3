"""Geometría de la ruta del camión (simulada). Distancias en línea recta; sin red.

Un punto es una tupla (lat, lon). La ruta va siempre de una entrada a una salida."""
import math
from itertools import permutations

RADIO_TIERRA_KM = 6371.0
MAX_PARADAS_EXACTO = 8  # hasta aquí se prueban todas las permutaciones
_EPS = 1e-9  # una mejora menor es ruido de redondeo


def haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return 2 * RADIO_TIERRA_KM * math.asin(math.sqrt(h))


def longitud_km(puntos: list[tuple[float, float]]) -> float:
    return sum(haversine_km(a, b) for a, b in zip(puntos, puntos[1:]))


def ordenar(entrada, salida, paradas: list[tuple[float, float]]) -> list[int]:
    """Índices de paradas en el orden de visita más corto entre entrada y salida.
    Exacto con MAX_PARADAS_EXACTO paradas o menos; con más, vecino más cercano y
    mejora 2-opt."""
    def largo(indices) -> float:
        return longitud_km([entrada, *(paradas[i] for i in indices), salida])

    if len(paradas) <= MAX_PARADAS_EXACTO:
        mejor, mejor_km = [], math.inf
        for orden in permutations(range(len(paradas))):
            km = largo(orden)
            if km < mejor_km - _EPS:
                mejor, mejor_km = list(orden), km
        return mejor

    libres, orden, actual = list(range(len(paradas))), [], entrada
    while libres:
        i = min(libres, key=lambda j: haversine_km(actual, paradas[j]))
        libres.remove(i)
        orden.append(i)
        actual = paradas[i]

    km, mejorado = largo(orden), True
    while mejorado:
        mejorado = False
        for i in range(len(orden) - 1):
            for j in range(i + 1, len(orden)):
                candidato = orden[:i] + orden[i:j + 1][::-1] + orden[j + 1:]
                km_candidato = largo(candidato)
                if km_candidato < km - _EPS:
                    orden, km, mejorado = candidato, km_candidato, True
    return orden


def desvio_km(recorrido: list[tuple[float, float]], punto) -> float:
    """Km extra de insertar punto en la mejor posición de recorrido (que incluye
    la entrada y la salida)."""
    return min(haversine_km(a, punto) + haversine_km(punto, b) - haversine_km(a, b)
               for a, b in zip(recorrido, recorrido[1:]))
