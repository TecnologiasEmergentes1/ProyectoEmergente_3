"""Alerta de batería baja: una vez por basurero, estrictamente POR DEBAJO del umbral."""
import pytest

from backend import alertas, main as servidor
from backend.alertas import MotorAlertas, umbral_bateria_baja
from backend.bot import Bot
from backend.telegram import Telegram, formatear_mensaje
from backend.validacion import Lectura
from simulador.simulador import Simulacion, bateria_simulada, mensaje_valido
from tests.test_bot import AUTORIZADO, SesionFalsa, msg


def con_bateria(v, nivel=30.0, bid=1, ts="2026-11-28T12:00:00Z"):
    return Lectura(bid, nivel, 100 - nivel, v, ts)


# ---- umbral ----
def test_umbral_por_defecto_3_3():
    assert umbral_bateria_baja() == 3.3


@pytest.mark.parametrize("valor,esperado", [
    ("3.5", 3.5), (" 3.1 ", 3.1), ("", 3.3), ("abc", 3.3),
    ("0", 3.3), ("-1", 3.3), ("nan", 3.3), ("inf", float("inf"))])
def test_umbral_desde_el_entorno(monkeypatch, valor, esperado):
    monkeypatch.setenv("BATERIA_BAJA_V", valor)
    assert umbral_bateria_baja() == esperado


def test_el_motor_toma_el_umbral_del_entorno(monkeypatch, db, reloj, notif):
    monkeypatch.setenv("BATERIA_BAJA_V", "3.6")
    assert MotorAlertas(db, notif, reloj=reloj).bateria_baja_v == 3.6


# ---- motor ----
def test_bateria_por_debajo_avisa_una_vez(motor, notif, b1):
    assert motor.procesar_lectura(b1, con_bateria(3.2)) == ["bateria_baja"]
    assert notif.tipos() == ["bateria_baja"]
    assert notif.baterias == [(1, 3.2)]


def test_no_repite_mientras_siga_baja(motor, notif, b1):
    for i, v in enumerate((3.2, 3.1, 3.2, 3.0)):
        assert motor.procesar_lectura(b1, con_bateria(v, ts=f"2026-11-28T12:0{i}:00Z")) \
            == (["bateria_baja"] if i == 0 else [])
    assert notif.tipos() == ["bateria_baja"]


def test_justo_en_el_umbral_no_alerta(motor, notif, b1):
    """Con 3.3 V (el piso del simulador) no hay alerta: es 'por debajo de'."""
    assert motor.procesar_lectura(b1, con_bateria(3.3)) == []
    assert motor.procesar_lectura(b1, con_bateria(3.31, ts="2026-11-28T12:01:00Z")) == []
    assert notif.tipos() == []


def test_vuelve_a_avisar_tras_subir_por_encima(motor, notif, b1):
    motor.procesar_lectura(b1, con_bateria(3.2, ts="2026-11-28T12:00:00Z"))
    motor.procesar_lectura(b1, con_bateria(3.9, ts="2026-11-28T12:01:00Z"))  # recargada
    assert motor.procesar_lectura(b1, con_bateria(3.2, ts="2026-11-28T12:02:00Z")) \
        == ["bateria_baja"]
    assert notif.tipos() == ["bateria_baja", "bateria_baja"]


def test_subir_justo_al_umbral_rearma(motor, notif, b1):
    motor.procesar_lectura(b1, con_bateria(3.2, ts="2026-11-28T12:00:00Z"))
    motor.procesar_lectura(b1, con_bateria(3.3, ts="2026-11-28T12:01:00Z"))
    motor.procesar_lectura(b1, con_bateria(3.2, ts="2026-11-28T12:02:00Z"))
    assert notif.tipos() == ["bateria_baja", "bateria_baja"]


def test_una_alerta_por_basurero(db, motor, notif, b1):
    b2 = db.obtener_basurero(2)
    motor.procesar_lectura(b1, con_bateria(3.1))
    motor.procesar_lectura(b2, con_bateria(3.1, bid=2))
    motor.procesar_lectura(b1, con_bateria(3.0, ts="2026-11-28T12:01:00Z"))
    assert notif.enviados == [(1, "bateria_baja", 30.0), (2, "bateria_baja", 30.0)]


def test_se_registra_en_la_bd(db, motor, b1):
    motor.procesar_lectura(b1, con_bateria(3.1))
    assert [a[0] for a in db.alertas_recientes(1, 10)] == ["bateria_baja"]


def test_umbral_propio_del_motor(db, reloj, notif, b1):
    m = MotorAlertas(db, notif, reloj=reloj, bateria_baja_v=3.8)
    assert m.procesar_lectura(b1, con_bateria(3.7)) == ["bateria_baja"]


def test_no_interfiere_con_las_alertas_de_nivel(motor, notif, b1):
    motor.procesar_lectura(b1, con_bateria(3.1, nivel=95.0))
    assert sorted(notif.tipos()) == ["bateria_baja", "rojo"]


def test_lectura_invalida_no_toca_el_estado_de_bateria(motor, notif, b1):
    motor.procesar_lectura(b1, con_bateria(3.1))
    motor.lectura_invalida(b1)
    motor.procesar_lectura(b1, con_bateria(3.1, ts="2026-11-28T12:05:00Z"))
    assert notif.tipos() == ["bateria_baja"]


def test_pipeline_completo(db, motor, notif):
    def payload(v, ts):
        return (b'{"id":1,"nivel_pct":30.0,"distancia_cm":70.0,"bateria_v":%s,"ts":"%s"}'
                % (str(v).encode(), ts.encode()))

    topico = "ciudadlimpia/basurero/1/nivel"
    assert servidor.procesar_mensaje(topico, payload(3.2, "2026-11-28T12:00:00Z"), db, motor) == "ok"
    servidor.procesar_mensaje(topico, payload(3.1, "2026-11-28T12:00:05Z"), db, motor)
    assert notif.tipos() == ["bateria_baja"]


# ---- Telegram ----
def test_mensaje_de_bateria_baja(b1):
    m = formatear_mensaje(b1, "bateria_baja", 30.0, "2026-11-28T23:40:00Z", bateria_v=3.2)
    assert m.splitlines()[0] == "🔋 Batería baja"
    assert b1.nombre in m and "Batería: 3.20 V" in m and "Nivel: 30.0%" in m


def test_la_alerta_va_al_supervisor_sin_botones(b1):
    s = SesionFalsa()
    tg = Telegram("TOKEN", f"{AUTORIZADO}", sesion=s, cuadrilla_chat_id="222")
    tg.enviar_alerta(b1, "bateria_baja", 30.0, "2026-11-28T23:40:00Z", 3.2)
    envios = s.de("sendMessage")
    assert [e["chat_id"] for e in envios] == [str(AUTORIZADO)]
    assert "reply_markup" not in envios[0]


def test_alertas_normales_no_muestran_bateria(b1):
    assert "Batería" not in formatear_mensaje(b1, "rojo", 92.0, "2026-11-28T23:40:00Z")


# ---- /estado ----
def test_estado_muestra_la_bateria(db, motor, tg_bateria):
    db.guardar_lectura(1, 50.0, 50.0, 3.85, "2026-11-28T23:40:00Z")
    texto = Bot(tg_bateria[0], db, motor).texto_estado()
    assert "Batería: 3.85 V" in texto and "BAJA" not in texto


def test_estado_marca_la_bateria_baja(db, motor, tg_bateria):
    db.guardar_lectura(1, 50.0, 50.0, 3.2, "2026-11-28T23:40:00Z")
    db.guardar_lectura(2, 50.0, 60.0, 3.3, "2026-11-28T23:40:00Z")  # justo en el umbral
    lineas = Bot(tg_bateria[0], db, motor).texto_estado().splitlines()
    assert "Batería: 3.20 V 🔋 BAJA" in next(l for l in lineas if "Batería: 3.20" in l)
    assert not any("3.30 V" in l and "BAJA" in l for l in lineas)


def test_estado_sin_lecturas_no_inventa_bateria(db, motor, tg_bateria):
    texto = Bot(tg_bateria[0], db, motor).texto_estado()
    assert "sin lecturas" in texto and "Batería" not in texto


def test_estado_por_comando(db, motor, tg_bateria):
    db.guardar_lectura(1, 50.0, 50.0, 3.2, "2026-11-28T23:40:00Z")
    bot = Bot(tg_bateria[0], db, motor)
    bot.procesar_update(msg("/estado"))
    assert "Batería: 3.20 V 🔋 BAJA" in tg_bateria[1].de("sendMessage")[0]["text"]


@pytest.fixture
def tg_bateria():
    s = SesionFalsa()
    return Telegram("TOKEN", f"{AUTORIZADO}", sesion=s), s


# ---- simulador ----
def test_bateria_normal_nunca_dispara_con_el_umbral_por_defecto():
    umbral = umbral_bateria_baja()
    for rondas in range(0, 5000):
        v = bateria_simulada(1, rondas)
        assert round(v, 2) >= umbral  # igual al umbral no es "por debajo"


def test_bateria_normal_baja_hasta_el_piso():
    assert bateria_simulada(1, 0) == pytest.approx(4.1)
    assert bateria_simulada(1, 10_000) == 3.3


def test_bateria_baja_solo_en_el_basurero_pedido():
    assert bateria_simulada(2, 0, bateria_baja_id=2) < umbral_bateria_baja()
    assert bateria_simulada(1, 0, bateria_baja_id=2) == pytest.approx(4.1)


def test_bateria_baja_sigue_un_umbral_distinto():
    assert bateria_simulada(1, 0, bateria_baja_id=1, umbral=3.8) < 3.8


def test_simulador_con_bateria_baja_dispara_una_sola_alerta(motor, notif, db):
    sim = Simulacion()
    b = db.obtener_basurero(1)
    import json
    for ronda in range(4):
        nivel = sim.avanzar(1)
        d = json.loads(mensaje_valido(b, nivel, bateria_simulada(1, ronda, 1)))
        motor.procesar_lectura(b, Lectura(1, d["nivel_pct"], d["distancia_cm"],
                                          d["bateria_v"], f"2026-11-28T12:00:0{ronda}Z"))
    assert notif.tipos() == ["bateria_baja"]


def test_simulador_normal_no_dispara_alertas_de_bateria(motor, notif, db):
    b = db.obtener_basurero(1)
    for ronda in (0, 100, 399, 400, 401, 5000):
        motor.procesar_lectura(b, Lectura(1, 30.0, 70.0, round(bateria_simulada(1, ronda), 2),
                                          f"2026-11-28T12:{ronda % 60:02d}:{ronda // 60 % 60:02d}Z"))
    assert "bateria_baja" not in notif.tipos()
