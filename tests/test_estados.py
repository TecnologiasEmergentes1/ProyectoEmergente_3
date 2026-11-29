import pytest

from backend.estados import AMARILLO, ROJO, VERDE, es_vaciado, estado_de


@pytest.mark.parametrize("nivel,esperado", [
    (0, VERDE), (69, VERDE), (69.9, VERDE),
    (70, AMARILLO), (89, AMARILLO), (89.9, AMARILLO),
    (90, ROJO), (100, ROJO),
])
def test_estado_de(nivel, esperado):
    assert estado_de(nivel) == esperado


def test_vaciado_requiere_caida_mayor_a_40():
    assert es_vaciado(95, 10)
    assert es_vaciado(80, 39.9)
    assert not es_vaciado(80, 40)      # exactamente 40: no es "más de 40"
    assert not es_vaciado(95, 60)
    assert not es_vaciado(50, 80)      # subida


def test_sin_lectura_previa_no_hay_vaciado():
    assert not es_vaciado(None, 5)
