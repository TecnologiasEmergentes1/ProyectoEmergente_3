"""Cola de salida: orden, reintentos, cierre y que nadie espere a Telegram.
Sin red."""
import json
import logging
import threading
import time

import pytest

from backend import main as servidor
from backend.alertas import MotorAlertas
from backend.bot import Bot
from backend.cola import ColaSalida, ErrorRed, LimiteTasa
from backend.telegram import Telegram
from tests.test_recoleccion import ALERTAS, asignaciones, boton, leer_nivel, msg

ENCOLADOS = {"sendMessage", "sendLocation", "editMessageText",
             "editMessageReplyMarkup"}


class Sesion:
    """guion: {metodo: [respuesta, ...]} consumido en orden; cada respuesta es
    (status, cuerpo) o una excepción. Sin guion responde 200. Si `compuerta`
    está puesta, los envíos encolables esperan a que se abra."""

    def __init__(self, guion=None, compuerta=None):
        self.guion, self.compuerta = guion or {}, compuerta
        self.llamadas, self.hilos = [], {}

    def post(self, url, json=None, timeout=None):
        metodo = url.rsplit("/", 1)[1]
        if self.compuerta and metodo in ENCOLADOS:
            self.compuerta.wait(10)
        self.llamadas.append((metodo, json))
        self.hilos.setdefault(metodo, set()).add(threading.current_thread().name)
        pasos = self.guion.get(metodo)
        paso = pasos.pop(0) if pasos else (200, "")
        if isinstance(paso, Exception):
            raise paso
        estado, cuerpo = paso

        class R:
            status_code, text = estado, cuerpo

            def json(_):
                return {"ok": True, "result": [] if metodo == "getUpdates" else True}
        return R()

    def metodos(self):
        return [m for m, _ in self.llamadas]


def limite(segundos):
    return (429, json.dumps({"ok": False, "error_code": 429,
                             "parameters": {"retry_after": segundos}}))


@pytest.fixture
def esperas():
    return []


@pytest.fixture
def cola(esperas):
    c = ColaSalida(esperar=lambda s: esperas.append(s)).iniciar()
    yield c
    c.cerrar(1)


def telegram(sesion, cola):
    return Telegram("TOKEN-SECRETO", str(ALERTAS), sesion=sesion, cola=cola)


# ---- 1. orden y hilo de envío ----
def test_el_trabajador_envia_en_orden_desde_su_hilo(cola, b1):
    s = Sesion()
    tg = telegram(s, cola)
    tg.enviar_alerta(b1, "rojo", 95.0, "2026-11-28T23:40:00Z")
    tg.editar_texto(ALERTAS, 7, "x")
    tg.quitar_botones(ALERTAS, 7)
    tg.enviar_texto(ALERTAS, "fin")
    assert cola.cerrar(2)
    assert s.metodos() == ["sendMessage", "sendLocation", "editMessageText",
                           "editMessageReplyMarkup", "sendMessage"]
    assert set().union(*s.hilos.values()) == {"cola-salida"}


def test_nada_se_cuela_entre_el_mensaje_y_su_ubicacion(cola, b1):
    compuerta = threading.Event()
    s = Sesion(compuerta=compuerta)
    tg = telegram(s, cola)
    hilos = [threading.Thread(target=tg.enviar_alerta,
                              args=(b1, "rojo", 95.0, "2026-11-28T23:40:00Z"))
             for _ in range(20)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    compuerta.set()
    assert cola.cerrar(2)
    assert s.metodos() == ["sendMessage", "sendLocation"] * 20


# ---- 2. nadie espera a Telegram ----
def test_el_polling_sigue_con_los_envios_trabados(db, reloj, cola):
    compuerta = threading.Event()
    s = Sesion(compuerta=compuerta)
    tg = telegram(s, cola)
    motor = MotorAlertas(db, tg, reloj=reloj)
    bot = Bot(tg, db, motor)
    inicio = time.monotonic()
    leer_nivel(motor, db, 92)                   # el motor solo encola la alerta
    bot.procesar_update(boton())
    bot.procesar_update(msg("/estado"))
    bot.procesar_update(msg("/ruta"))
    bot.procesar_update(boton())                # segunda pulsación
    assert time.monotonic() - inicio < 2
    assert asignaciones(db)[0][3] == "pendiente"
    assert s.metodos() == ["answerCallbackQuery"] * 2
    assert s.hilos["answerCallbackQuery"] == {threading.current_thread().name}
    compuerta.set()
    assert cola.cerrar(2)
    assert s.metodos().count("sendMessage") >= 3
    assert "editMessageText" in s.metodos()


# ---- 3. reintentos ----
def test_429_espera_retry_after_y_reintenta(cola, esperas):
    s = Sesion({"sendMessage": [limite(7), limite(3)]})
    telegram(s, cola).enviar_texto(ALERTAS, "hola")
    assert cola.cerrar(2)
    assert esperas == [7, 3] and len(s.llamadas) == 3


def test_los_429_no_gastan_los_reintentos_de_red(cola, esperas):
    s = Sesion({"sendMessage": [limite(1)] * 5 + [ConnectionError()] * 3})
    telegram(s, cola).enviar_texto(ALERTAS, "hola")
    assert cola.cerrar(2)
    assert len(s.llamadas) == 9                 # el 9.º sale bien


@pytest.mark.parametrize("fallo", [ConnectionError(), TimeoutError(), (502, "")])
def test_error_de_red_reintenta_3_veces_y_sigue_con_lo_demas(cola, esperas, caplog,
                                                             fallo):
    s = Sesion({"sendMessage": [fallo] * 4})
    tg = telegram(s, cola)
    tg.enviar_texto(ALERTAS, "se pierde")
    tg.enviar_texto(ALERTAS, "llega")
    assert cola.cerrar(2)
    assert [d["text"] for _, d in s.llamadas] == ["se pierde"] * 4 + ["llega"]
    assert esperas == [1, 2, 4]
    errores = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errores) == 1
    assert "TOKEN-SECRETO" not in caplog.text


def test_error_de_red_que_se_recupera(cola, caplog):
    s = Sesion({"sendMessage": [ConnectionError()]})
    telegram(s, cola).enviar_texto(ALERTAS, "hola")
    assert cola.cerrar(2) and len(s.llamadas) == 2
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_un_400_no_se_reintenta(cola):
    s = Sesion({"sendMessage": [(400, "chat not found")]})
    telegram(s, cola).enviar_texto(ALERTAS, "hola")
    assert cola.cerrar(2) and len(s.llamadas) == 1


def test_message_is_not_modified_sigue_siendo_silencioso(cola, caplog):
    s = Sesion({"editMessageReplyMarkup": [(400, "message is not modified")]})
    telegram(s, cola).quitar_botones(ALERTAS, 7)
    assert cola.cerrar(2) and len(s.llamadas) == 1 and caplog.records == []


def test_una_tarea_rota_no_mata_al_trabajador(cola):
    hechos = []

    def rota():
        raise ValueError("bug")
    cola.encolar(rota)
    cola.encolar(lambda: hechos.append(1))
    assert cola.cerrar(2) and hechos == [1]


# ---- 4. cierre ----
def test_cerrar_vacia_la_cola():
    cola, hechos = ColaSalida().iniciar(), []
    for n in range(20):
        cola.encolar(lambda n=n: (time.sleep(0.005), hechos.append(n)))
    assert cola.cerrar(5) is True
    assert hechos == list(range(20))


@pytest.mark.parametrize("fallo", [None, LimiteTasa(60), ErrorRed("x")])
def test_cerrar_no_pasa_del_plazo(fallo, caplog):
    """Envío colgado, retry_after largo o red caída: se sale igual."""
    suelta = threading.Event()
    cola = ColaSalida(esperas_red=(60,)).iniciar()

    def tarea():
        if fallo:
            raise fallo
        suelta.wait(10)
    cola.encolar(tarea)
    cola.encolar(lambda: None)
    inicio = time.monotonic()
    assert cola.cerrar(0.3) is False
    assert time.monotonic() - inicio < 1.5
    assert "sin completar" in caplog.text
    suelta.set()
    cola._hilo.join(2)
    assert not cola._hilo.is_alive()


def test_el_plazo_de_cierre_del_servidor_es_de_5_segundos():
    assert servidor.PLAZO_CIERRE_S == 5


def test_ctrl_c_envia_lo_pendiente_antes_de_salir(monkeypatch, tmp_path):
    sesion = Sesion()
    post = sesion.post

    def post_lento(url, json=None, timeout=None):
        time.sleep(0.05)                         # aún sin enviar al pulsar Ctrl+C
        return post(url, json=json, timeout=timeout)
    sesion.post = post_lento

    class ClienteFalso:
        def __init__(self, *a):
            pass

        def connect(self, *a):
            pass

        def publish(self, *a, **k):
            pass

        def loop_forever(self):
            class Mensaje:
                topic = "ciudadlimpia/basurero/1/nivel"
                payload = json.dumps({
                    "id": 1, "nivel_pct": 95, "distancia_cm": 5, "bateria_v": 3.9,
                    "ts": "2026-11-28T12:00:00Z"}).encode()
            self.on_message(self, None, Mensaje())
            raise KeyboardInterrupt

    monkeypatch.setattr("paho.mqtt.client.Client", ClienteFalso)
    monkeypatch.setattr(servidor, "Telegram",
                        lambda *a, **k: Telegram(*a, sesion=sesion, **k))
    for nombre, valor in (("TELEGRAM_TOKEN", "X"), ("TELEGRAM_CHAT_ID", "111"),
                          ("TELEGRAM_CUADRILLA_CHAT_ID", ""),
                          ("DB_PATH", str(tmp_path / "s.db"))):
        monkeypatch.setenv(nombre, valor)       # tienen prioridad sobre .env
    servidor.main()
    enviados = [m for m in sesion.metodos() if m in ENCOLADOS]
    assert enviados == ["sendMessage", "sendLocation"]
