import json

import pytest

from backend.validacion import (Duplicado, ErrorValidacion, id_desde_topico,
                                validar_lectura)

BASE = {"id": 1, "nivel_pct": 92.0, "distancia_cm": 8.0, "bateria_v": 3.9,
        "ts": "2026-11-28T23:40:00Z"}


def msg(**cambios):
    d = {**BASE, **cambios}
    return json.dumps({k: v for k, v in d.items() if v is not None})


def test_lectura_valida():
    l = validar_lectura(msg(), 100, id_topico=1)
    assert (l.basurero_id, l.nivel_pct, l.distancia_cm) == (1, 92.0, 8.0)


@pytest.mark.parametrize("crudo", ["{no es json", "", "[1,2]", "null"])
def test_json_mal_formado(crudo):
    with pytest.raises(ErrorValidacion):
        validar_lectura(crudo, 100)


@pytest.mark.parametrize("nivel", [-0.1, 100.1, 150])
def test_nivel_fuera_de_rango(nivel):
    with pytest.raises(ErrorValidacion):
        validar_lectura(msg(nivel_pct=nivel), 100)


@pytest.mark.parametrize("nivel", [0, 100])
def test_nivel_en_los_limites_es_valido(nivel):
    validar_lectura(msg(nivel_pct=nivel), 100)


def test_distancia_negativa():
    with pytest.raises(ErrorValidacion):
        validar_lectura(msg(distancia_cm=-1), 100)


def test_distancia_mayor_que_altura_mas_5():
    validar_lectura(msg(distancia_cm=105), 100)  # justo en el límite: válida
    with pytest.raises(ErrorValidacion):
        validar_lectura(msg(distancia_cm=105.1), 100)


@pytest.mark.parametrize("campo", ["id", "nivel_pct", "distancia_cm", "bateria_v", "ts"])
def test_campo_faltante(campo):
    with pytest.raises(ErrorValidacion):
        validar_lectura(msg(**{campo: None}), 100)


def test_tipos_incorrectos():
    with pytest.raises(ErrorValidacion):
        validar_lectura(msg(nivel_pct="92"), 100)
    with pytest.raises(ErrorValidacion):
        validar_lectura(msg(nivel_pct=True), 100)
    with pytest.raises(ErrorValidacion):
        validar_lectura(msg(ts="ayer"), 100)


def test_id_no_coincide_con_tema():
    with pytest.raises(ErrorValidacion):
        validar_lectura(msg(id=2), 100, id_topico=1)


def test_duplicado():
    vistos = {(1, "2026-11-28T23:40:00Z")}
    with pytest.raises(Duplicado):
        validar_lectura(msg(), 100, 1, lambda b, ts: (b, ts) in vistos)
    validar_lectura(msg(ts="2026-11-28T23:41:00Z"), 100, 1,
                    lambda b, ts: (b, ts) in vistos)


def test_id_desde_topico():
    assert id_desde_topico("ciudadlimpia/basurero/12/nivel") == 12
    assert id_desde_topico("ciudadlimpia/basurero/x/nivel") is None
    assert id_desde_topico("otro/tema") is None
