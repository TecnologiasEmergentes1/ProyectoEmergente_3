from datetime import datetime, timedelta, timezone

import pytest

from backend.alertas import MotorAlertas
from backend.db import BaseDatos
from backend.validacion import Lectura


class RelojFalso:
    def __init__(self):
        self.t = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t

    def avanzar(self, **kw):
        self.t += timedelta(**kw)


class NotificadorFalso:
    def __init__(self):
        self.enviados = []
        self.avisos = []

    def enviar_aviso(self, texto):
        self.avisos.append(texto)

    def enviar_alerta(self, basurero, tipo, nivel_pct, ts):
        self.enviados.append((basurero.id, tipo, nivel_pct))

    def tipos(self):
        return [t for _, t, _ in self.enviados]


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
