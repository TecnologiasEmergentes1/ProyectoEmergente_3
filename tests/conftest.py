from datetime import datetime, timedelta, timezone

import pytest

from backend.alertas import MotorAlertas
from backend.db import BaseDatos
from backend.validacion import Lectura


class RelojFalso:
    """Reloj controlable para pruebas (evita depender de la hora real)."""

    def __init__(self):
        self.t = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t

    def avanzar(self, **kw):
        """Avanza el tiempo actual. Ej: avanzar(minutes=5)."""
        self.t += timedelta(**kw)


class NotificadorFalso:
    """Doble de prueba: captura avisos/alertas en memoria."""

    def __init__(self):
        self.enviados = []
        self.avisos = []

    def enviar_aviso(self, texto):
        self.avisos.append(texto)

    def enviar_alerta(self, basurero, tipo, nivel_pct, ts):
        self.enviados.append((basurero.id, tipo, nivel_pct))

    def tipos(self):
        """Devuelve solo los tipos de alerta enviados, en orden."""
        return [tipo for _, tipo, _ in self.enviados]


@pytest.fixture(autouse=True)
def sin_llm(monkeypatch):
    """Ninguna prueba usa por accidente el LLM ni la ruta configurados en el
    entorno."""
    for var in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL", "LLM_TIMEOUT",
                "RUTA_ENTRADA_LAT", "RUTA_ENTRADA_LON", "RUTA_SALIDA_LAT",
                "RUTA_SALIDA_LON", "RUTA_DESVIO_MAX_KM"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def db():
    d = BaseDatos(":memory:")
    d.sembrar()
    return d


@pytest.fixture
def reloj():
    return RelojFalso()


@pytest.fixture
def notif():
    return NotificadorFalso()


@pytest.fixture
def motor(db, reloj, notif):
    return MotorAlertas(db, notif, reloj=reloj)


@pytest.fixture
def b1(db):
    return db.obtener_basurero(1)


def lectura(nivel, bid=1, ts="2026-11-28T12:00:00Z"):
    return Lectura(bid, nivel, 100 - nivel, 3.9, ts)
