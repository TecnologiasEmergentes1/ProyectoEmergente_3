"""Los proyectos wokwi/basurero{N} deben coincidir con BASUREROS_EJEMPLO y entre sí."""
import json
import re
from pathlib import Path

import pytest

from backend.db import BASUREROS_EJEMPLO
from backend import estados, validacion

WOKWI = Path(__file__).resolve().parent.parent / "wokwi"
_ID = re.compile(r"^const int BASURERO_ID = (\d+);$", re.M)
_ALTURA = re.compile(r"^const float ALTURA_CM = ([\d.]+);$", re.M)


def _sketch(bid: int) -> str:
    return (WOKWI / f"basurero{bid}" / "sketch.ino").read_text(encoding="utf-8")


def _sin_config(texto: str) -> str:
    return _ALTURA.sub("", _ID.sub("", texto))


@pytest.mark.parametrize("b", BASUREROS_EJEMPLO, ids=lambda b: f"basurero{b.id}")
def test_proyecto_completo(b):
    carpeta = WOKWI / f"basurero{b.id}"
    for nombre in ("sketch.ino", "diagram.json", "libraries.txt"):
        assert (carpeta / nombre).is_file(), f"falta {carpeta / nombre}"


@pytest.mark.parametrize("b", BASUREROS_EJEMPLO, ids=lambda b: f"basurero{b.id}")
def test_id_y_altura_como_en_la_bd(b):
    texto = _sketch(b.id)
    assert [int(x) for x in _ID.findall(texto)] == [b.id]
    assert [float(x) for x in _ALTURA.findall(texto)] == [b.altura_cm]


def test_sketches_iguales_salvo_id_y_altura():
    base = _sin_config(_sketch(BASUREROS_EJEMPLO[0].id))
    for b in BASUREROS_EJEMPLO[1:]:
        assert _sin_config(_sketch(b.id)) == base, (
            f"wokwi/basurero{b.id}/sketch.ino difiere de basurero"
            f"{BASUREROS_EJEMPLO[0].id} en algo más que BASURERO_ID/ALTURA_CM")


def test_umbrales_y_margen_como_en_el_servidor():
    texto = _sketch(BASUREROS_EJEMPLO[0].id)

    def constante(nombre):
        m = re.search(rf"^const float {nombre} = ([\d.]+);$", texto, re.M)
        assert m, f"falta {nombre} en sketch.ino"
        return float(m.group(1))

    assert constante("UMBRAL_AMARILLO") == estados.UMBRAL_AMARILLO
    assert constante("UMBRAL_ROJO") == estados.UMBRAL_ROJO
    assert constante("MARGEN_DISTANCIA_CM") == validacion.MARGEN_DISTANCIA_CM


@pytest.mark.parametrize("b", BASUREROS_EJEMPLO, ids=lambda b: f"basurero{b.id}")
def test_diagrama_valido(b):
    d = json.loads((WOKWI / f"basurero{b.id}" / "diagram.json").read_text(encoding="utf-8"))
    ids = {p["id"] for p in d["parts"]}
    for c in d["connections"]:
        for extremo in c[:2]:
            parte = extremo.split(":")[0]
            assert parte.startswith("$") or parte in ids, f"conexión a parte inexistente: {extremo}"
    sonar = next(p for p in d["parts"] if p["type"] == "wokwi-hc-sr04")
    # La distancia inicial tiene que dar una lectura válida para el servidor.
    assert 2 <= float(sonar["attrs"]["distance"]) <= b.altura_cm
