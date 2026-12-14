"""Prefijo MQTT configurable (punto 2)."""
from backend import alertas, main as servidor, validacion
from simulador.simulador import Simulacion, topico_nivel


def test_prefijo_mqtt_por_defecto(monkeypatch):
    monkeypatch.delenv("MQTT_PREFIJO", raising=False)
    assert validacion.prefijo_mqtt() == "ciudadlimpia"
    assert servidor.topico_nivel() == "ciudadlimpia/basurero/+/nivel"
    assert alertas.topico_recoleccion(1) == "ciudadlimpia/basurero/1/recoleccion"
    assert alertas.topico_cancelacion(1) == "ciudadlimpia/basurero/1/cancelacion"


def test_prefijo_mqtt_configurable(monkeypatch):
    monkeypatch.setenv("MQTT_PREFIJO", "ciudadlimpia-g3-test")
    assert validacion.prefijo_mqtt() == "ciudadlimpia-g3-test"
    assert servidor.topico_nivel() == "ciudadlimpia-g3-test/basurero/+/nivel"
    assert alertas.topico_recoleccion(2) == "ciudadlimpia-g3-test/basurero/2/recoleccion"
    assert alertas.topico_cancelacion(2) == "ciudadlimpia-g3-test/basurero/2/cancelacion"
    assert validacion.id_desde_topico("ciudadlimpia-g3-test/basurero/7/nivel") == 7
    assert validacion.id_desde_topico("ciudadlimpia/basurero/7/nivel") is None


def test_id_desde_topico_acepta_prefijo_explicito(monkeypatch):
    monkeypatch.delenv("MQTT_PREFIJO", raising=False)
    assert validacion.id_desde_topico("equipo-x/basurero/3/nivel", prefijo="equipo-x") == 3
    assert validacion.id_desde_topico("ciudadlimpia/basurero/3/nivel", prefijo="equipo-x") is None


def test_simulador_usa_prefijo(monkeypatch):
    monkeypatch.setenv("MQTT_PREFIJO", "ciudadlimpia-g3-test")
    sim = Simulacion()
    assert topico_nivel(1) == "ciudadlimpia-g3-test/basurero/1/nivel"
    espera = sim.recibir_orden("ciudadlimpia-g3-test/basurero/1/recoleccion", b"{}")
    assert espera is not None
    assert sim.cancelar("ciudadlimpia-g3-test/basurero/1/cancelacion") is True
    # no debe aceptar otro prefijo
    sim2 = Simulacion()
    assert sim2.recibir_orden("ciudadlimpia/basurero/1/recoleccion", b"{}") is None
