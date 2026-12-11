"""Selección y orden de la ruta según la ubicación. Sin red (no hay key de LLM)."""
import random
from itertools import permutations

import pytest

from backend import agente, ruta
from backend.db import BASUREROS_EJEMPLO, BaseDatos
from simulador.simulador import NIVELES_DEMO, Simulacion
from tests.test_recoleccion import bot, publicados, sesion, tg  # noqa: F401 (fixtures)
from tests.test_recoleccion import leer_nivel, msg

ENTRADA, SALIDA = (14.11135, -87.19), (14.08065, -87.19)
LON = -87.19


def basurero(bid, nivel, lat, lon=LON, velocidad=0.0, edad=1, pendiente=False):
    return {"id": bid, "nombre": f"B{bid}", "lat": lat, "lon": lon,
            "nivel_pct": nivel, "bateria_v": 3.9, "minutos_en_rojo": 0,
            "pendiente": pendiente, "antiguedad_min": edad,
            "velocidad_pct_h": velocidad}


NORTE, MEDIO, SUR = 14.110, 14.096, 14.082
CERCA = (14.103, -87.18861)   # a 150 m de la línea
LEJOS = (14.089, -87.18165)   # a 900 m


@pytest.fixture
def entrada(monkeypatch):
    for nombre, valor in (("ENTRADA_LAT", ENTRADA[0]), ("ENTRADA_LON", ENTRADA[1]),
                          ("SALIDA_LAT", SALIDA[0]), ("SALIDA_LON", SALIDA[1]),
                          ("DESVIO_MAX_KM", 0.30)):
        monkeypatch.setenv(f"RUTA_{nombre}", str(valor))


@pytest.mark.usefixtures("entrada")
def test_rojos_de_norte_a_sur_aunque_el_nivel_diga_otra_cosa():
    r = agente.proponer_ruta([
        basurero(1, 91, SUR), basurero(2, 100, MEDIO), basurero(3, 93, NORTE)])
    assert r["orden"] == [3, 2, 1]
    assert set(r["tipos"].values()) == {"rojo"}
    esperada = ruta.longitud_km([ENTRADA, (NORTE, LON), (MEDIO, LON), (SUR, LON), SALIDA])
    assert r["distancia_km"] == round(esperada, 2) == 3.41


@pytest.mark.usefixtures("entrada")
def test_el_amarillo_cercano_entra_y_el_lejano_no():
    r = agente.proponer_ruta([
        basurero(1, 95, NORTE), basurero(3, 95, MEDIO), basurero(2, 95, SUR),
        basurero(4, 73, *CERCA), basurero(5, 75, *LEJOS)])
    assert r["orden"] == [1, 4, 3, 2]
    assert r["tipos"][4] == "amarillo de paso"
    [f] = r["fuera"]
    assert f == {"id": 5, "motivo": "desvío de 0.82 km (máximo 0.30)"}


@pytest.mark.usefixtures("entrada")
def test_el_desvio_maximo_decide_cuales_entran(monkeypatch):
    monkeypatch.setenv("RUTA_DESVIO_MAX_KM", "1")
    r = agente.proponer_ruta([basurero(5, 75, *LEJOS), basurero(4, 73, *CERCA)])
    assert r["orden"] == [4, 5] and r["fuera"] == []


@pytest.mark.usefixtures("entrada")
def test_solo_amarillos_lejanos_deja_la_ruta_vacia():
    r = agente.proponer_ruta([basurero(5, 75, *LEJOS)])
    assert r["orden"] == [] and [f["id"] for f in r["fuera"]] == [5]


@pytest.mark.usefixtures("entrada")
@pytest.mark.parametrize("nivel, velocidad, tipo", [
    (80, 0.0, "amarillo urgente"),
    (79.9, 0.0, None),
    (76, 2.1, "amarillo urgente"),   # 11.4 horas
    (76, 2.0, None),                 # 12 horas justas
    (76, None, None),
    (76, -5.0, None),
])
def test_amarillo_urgente_por_nivel_o_velocidad(nivel, velocidad, tipo):
    r = agente.proponer_ruta([basurero(5, nivel, *LEJOS, velocidad=velocidad)])
    assert r["orden"] == ([5] if tipo else [])
    assert r["tipos"].get(5) == tipo


@pytest.mark.parametrize("variable", ["RUTA_ENTRADA_LAT", "RUTA_ENTRADA_LON"])
def test_sin_entrada_usa_el_orden_por_nivel_y_avisa(entrada, monkeypatch, variable):
    monkeypatch.setenv(variable, "")
    r = agente.proponer_ruta([
        basurero(1, 91, SUR), basurero(2, 100, MEDIO), basurero(5, 75, *LEJOS)])
    assert r["orden"] == [2, 1, 5] and r["fuera"] == []
    assert r["distancia_km"] is None and r["entrada"] is None
    assert "Sin entrada configurada" in r["resumen"]


def test_sin_salida_se_usa_la_entrada(entrada, monkeypatch):
    monkeypatch.delenv("RUTA_SALIDA_LAT")
    r = agente.proponer_ruta([basurero(1, 95, NORTE)])
    assert r["salida"] == r["entrada"] == ENTRADA
    assert r["distancia_km"] == round(2 * ruta.haversine_km(ENTRADA, (NORTE, LON)), 2)


@pytest.mark.usefixtures("entrada")
def test_basurero_sin_coordenadas():
    r = agente.proponer_ruta([
        basurero(1, 95, None, None), basurero(2, 95, SUR),
        basurero(3, 75, None, None), basurero(4, 95, NORTE)])
    assert r["orden"] == [4, 2, 1]
    assert r["fuera"] == [{"id": 3, "motivo": "sin coordenadas"}]
    assert "sin coordenadas: #1" in r["resumen"]
    assert r["distancia_km"] == 3.41


@pytest.mark.usefixtures("entrada")
def test_verdes_y_pendientes_nunca_entran():
    r = agente.proponer_ruta([
        basurero(1, 69, NORTE), basurero(2, 99, SUR, pendiente=True)])
    assert r["orden"] == [] and r["fuera"] == []


@pytest.mark.usefixtures("entrada")
def test_mas_de_8_paradas():
    lats = [14.110 - 0.0025 * i for i in range(12)]
    ids = list(range(1, 13))
    random.Random(1).shuffle(ids)
    r = agente.proponer_ruta([basurero(i, 95, lat) for i, lat in zip(ids, lats)])
    assert r["orden"] == ids   # de norte a sur
    assert r["distancia_km"] == 3.41


def test_2opt_visita_todo_y_se_acerca_al_optimo():
    azar = random.Random(7)
    puntos = [(14.08 + azar.random() * 0.03, -87.20 + azar.random() * 0.02)
              for _ in range(9)]

    def largo(orden):
        return ruta.longitud_km([ENTRADA, *(puntos[i] for i in orden), SALIDA])

    orden = ruta.ordenar(ENTRADA, SALIDA, puntos)   # 9 paradas: heurística
    assert sorted(orden) == list(range(9))
    assert largo(orden) <= 1.1 * min(map(largo, permutations(range(9))))


def test_haversine():
    assert ruta.haversine_km((14.0, -87.0), (15.0, -87.0)) == pytest.approx(111.19, 0.01)


# ---- demo y Telegram ----
@pytest.mark.usefixtures("entrada")
def test_demo_en_telegram(bot, sesion, db, motor):
    for bid, nivel in NIVELES_DEMO.items():
        leer_nivel(motor, db, nivel, bid)
    sesion.llamadas.clear()
    bot.procesar_update(msg("/ruta"))
    texto = sesion.de("sendMessage")[-1]["text"]
    paradas = [l for l in texto.splitlines() if l[:2] in ("1.", "2.", "3.", "4.")]
    assert [l.split("(#")[1] for l in paradas] == ["1)", "4)", "3)", "2)"]
    assert "Nivel: 73.0% · amarillo de paso" in texto
    assert "Distancia total estimada: 3.4" in texto
    assert "Amarillos que quedan fuera:" in texto
    assert "(#5), 75.0%: desvío de 0.82 km" in texto
    assert texto.endswith(
        "https://www.google.com/maps/dir/14.11135,-87.19000/14.11000,-87.19000/"
        "14.10300,-87.18861/14.09600,-87.19000/14.08200,-87.19000/14.08065,-87.19000")


@pytest.mark.usefixtures("entrada")
def test_telegram_sin_paradas_igual_muestra_los_que_quedan_fuera(bot, sesion, db, motor):
    leer_nivel(motor, db, 75, 5)
    sesion.llamadas.clear()
    bot.procesar_update(msg("/ruta"))
    texto = sesion.de("sendMessage")[-1]["text"]
    assert "No hay basureros" in texto and "(#5)" in texto
    assert db.contar("rutas") == 0


def test_sembrar_actualiza_coordenadas_de_una_base_anterior(tmp_path):
    d = BaseDatos(str(tmp_path / "v.db"))
    d.sembrar()
    d._ejecutar("UPDATE basureros SET lat=0, lon=0, nombre='Mío' WHERE id=1", commit=True)
    d._ejecutar("DELETE FROM basureros WHERE id>3", commit=True)
    d.sembrar()
    b = d.obtener_basurero(1)
    assert (b.lat, b.lon, b.nombre) == (14.11, -87.19, "Mío")
    assert [b.id for b in d.listar_basureros()] == [b.id for b in BASUREROS_EJEMPLO]


def test_simulador_demo_mantiene_los_niveles():
    sim = Simulacion(demo=True)
    assert [sim.avanzar(b.id) for b in BASUREROS_EJEMPLO] == list(NIVELES_DEMO.values())
