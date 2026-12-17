import json

import pytest

from backend.main import procesar_mensaje
from backend.telegram import Telegram, formatear_mensaje
from tests.conftest import lectura


def test_amarillo_una_sola_vez(motor, notif, b1):
    for n in (50, 72, 75, 80, 85):
        motor.procesar_lectura(b1, lectura(n))
    assert notif.tipos() == ["amarillo"]


def test_verde_no_alerta(motor, notif, b1):
    motor.procesar_lectura(b1, lectura(40))
    assert notif.enviados == []


def test_rojo_inmediato_y_cada_60_min(motor, notif, b1, reloj):
    motor.procesar_lectura(b1, lectura(91))
    assert notif.tipos() == ["rojo"]
    reloj.avanzar(minutes=59)
    motor.procesar_lectura(b1, lectura(93))
    assert notif.tipos() == ["rojo"]          # aún no pasan 60 min
    reloj.avanzar(minutes=1)
    motor.procesar_lectura(b1, lectura(94))
    assert notif.tipos() == ["rojo", "rojo"]  # 60 min exactos
    reloj.avanzar(minutes=30)
    motor.procesar_lectura(b1, lectura(95))
    assert notif.tipos() == ["rojo", "rojo"]
    reloj.avanzar(minutes=30)
    motor.procesar_lectura(b1, lectura(96))
    assert notif.tipos() == ["rojo"] * 3


def test_subida_directa_a_rojo_no_dispara_amarillo(motor, notif, b1):
    motor.procesar_lectura(b1, lectura(60))
    motor.procesar_lectura(b1, lectura(95))
    assert notif.tipos() == ["rojo"]


def test_rojo_seguido_de_amarillo_no_repite_aviso(motor, notif, b1):
    motor.procesar_lectura(b1, lectura(75))   # amarillo
    motor.procesar_lectura(b1, lectura(91))   # rojo
    motor.procesar_lectura(b1, lectura(88))   # baja a amarillo sin vaciado
    assert notif.tipos() == ["amarillo", "rojo"]


def test_vaciado_registra_y_reinicia_avisos(motor, notif, b1, db, reloj):
    motor.procesar_lectura(b1, lectura(75))
    motor.procesar_lectura(b1, lectura(95))
    assert notif.tipos() == ["amarillo", "rojo"]
    reloj.avanzar(minutes=5)
    motor.procesar_lectura(b1, lectura(10))   # caída de 85 puntos
    assert db.contar("vaciados") == 1
    assert notif.tipos() == ["amarillo", "rojo"]
    # el ciclo vuelve a empezar: amarillo y rojo se avisan de nuevo, sin esperar 60 min
    reloj.avanzar(minutes=1)
    motor.procesar_lectura(b1, lectura(75))
    motor.procesar_lectura(b1, lectura(92))
    assert notif.tipos() == ["amarillo", "rojo", "amarillo", "rojo"]


def test_caida_pequena_no_es_vaciado(motor, db, b1):
    motor.procesar_lectura(b1, lectura(95))
    motor.procesar_lectura(b1, lectura(60))   # caída de 35
    assert db.contar("vaciados") == 0


def test_bajar_a_verde_reinicia_avisos(motor, notif, b1):
    motor.procesar_lectura(b1, lectura(75))
    motor.procesar_lectura(b1, lectura(60))
    motor.procesar_lectura(b1, lectura(75))
    assert notif.tipos() == ["amarillo", "amarillo"]


def test_alertas_se_guardan_en_bd(motor, db, b1):
    motor.procesar_lectura(b1, lectura(95))
    assert db.contar("alertas") == 1


def test_tres_invalidas_seguidas_alertan_una_vez(motor, notif, b1):
    motor.lectura_invalida(b1)
    motor.lectura_invalida(b1)
    assert notif.enviados == []
    motor.lectura_invalida(b1)
    motor.lectura_invalida(b1)
    assert notif.tipos() == ["sensor_falla"]


def test_lectura_valida_corta_la_racha_de_invalidas(motor, notif, b1):
    motor.lectura_invalida(b1)
    motor.lectura_invalida(b1)
    motor.procesar_lectura(b1, lectura(30))
    motor.lectura_invalida(b1)
    motor.lectura_invalida(b1)
    assert notif.enviados == []


def test_sin_comunicacion_a_los_30_min(motor, notif, reloj, b1):
    reloj.avanzar(minutes=29)
    assert motor.revisar_silencio() == []
    reloj.avanzar(minutes=1)
    assert {b for b, _ in motor.revisar_silencio()} == {1, 2, 3, 4, 5}
    assert notif.tipos() == ["sin_comunicacion"] * 5
    reloj.avanzar(minutes=10)
    assert motor.revisar_silencio() == []     # no se repite


def test_sin_comunicacion_solo_el_basurero_callado(motor, notif, reloj, db):
    for _ in range(4):
        reloj.avanzar(minutes=10)
        for bid in (1, 3, 4, 5):
            motor.procesar_lectura(db.obtener_basurero(bid), lectura(30, bid))
        motor.revisar_silencio()
    assert [b for b, *_ in notif.enviados] == [2]


def test_falla_del_notificador_no_rompe_el_motor(db, reloj, b1):
    class Roto:
        def enviar_alerta(self, *a):
            raise RuntimeError("sin red")
    from backend.alertas import MotorAlertas
    m = MotorAlertas(db, Roto(), reloj=reloj)
    assert m.procesar_lectura(b1, lectura(95)) == ["rojo"]
    assert db.contar("alertas") == 1


# ---- pipeline completo (sin MQTT) ----
def _payload(nivel=50.0, ts="2026-11-28T12:00:00Z", **kw):
    d = {"id": 1, "nivel_pct": nivel, "distancia_cm": 100 - nivel,
         "bateria_v": 3.9, "ts": ts, **kw}
    return json.dumps(d).encode()


def test_pipeline_guarda_valida_y_descarta_duplicado(db, motor):
    t = "ciudadlimpia/basurero/1/nivel"
    assert procesar_mensaje(t, _payload(), db, motor) == "ok"
    assert procesar_mensaje(t, _payload(), db, motor) == "duplicado"
    assert procesar_mensaje(t, _payload(nivel=150), db, motor) == "invalido"
    assert procesar_mensaje(t, b"{roto", db, motor) == "invalido"
    assert procesar_mensaje("ciudadlimpia/basurero/99/nivel", _payload(), db, motor) == "desconocido"
    assert db.contar("lecturas") == 1


def test_pipeline_tres_invalidas_generan_sensor_falla(db, motor, notif):
    t = "ciudadlimpia/basurero/1/nivel"
    for _ in range(3):
        procesar_mensaje(t, b"{roto", db, motor)
    assert notif.tipos() == ["sensor_falla"]


def test_duplicados_no_cuentan_como_falla(db, motor, notif):
    t = "ciudadlimpia/basurero/1/nivel"
    procesar_mensaje(t, _payload(), db, motor)
    for _ in range(5):
        procesar_mensaje(t, _payload(), db, motor)
    assert notif.enviados == []


@pytest.mark.parametrize("carrera", [False, True], ids=["secuencial", "carrera"])
def test_misma_lectura_dos_veces_se_guarda_una(db, motor, monkeypatch, caplog, carrera):
    if carrera:
        # La otra copia se inserta después de nuestro SELECT: salta la restricción UNIQUE.
        monkeypatch.setattr(db, "existe_lectura", lambda bid, ts: False)
    procesadas = []
    monkeypatch.setattr(motor, "procesar_lectura", lambda b, l: procesadas.append(l))
    caplog.set_level("INFO", logger="main")
    t = "ciudadlimpia/basurero/1/nivel"
    assert procesar_mensaje(t, _payload(), db, motor) == "ok"
    assert procesar_mensaje(t, _payload(), db, motor) == "duplicado"
    assert db.contar("lecturas") == 1
    assert len(procesadas) == 1  # la duplicada no llega a alertas ni vaciados
    assert caplog.record_tuples == [
        ("main", 20, "Descartado: lectura duplicada (1, 2026-11-28T12:00:00Z)")]


# ---- Telegram (sesión HTTP simulada, sin red) ----
class SesionFalsa:
    def __init__(self, fallar=False):
        self.llamadas, self.fallar = [], fallar

    def post(self, url, json=None, timeout=None):
        self.llamadas.append((url, json))
        if self.fallar:
            raise ConnectionError("sin red")

        class R:
            status_code, text = 200, "ok"
        return R()


def test_telegram_envia_mensaje_y_ubicacion(b1):
    s = SesionFalsa()
    tg = Telegram("TOKEN", "CHAT", sesion=s)
    assert tg.enviar_alerta(b1, "rojo", 92.0, "2026-11-28T23:40:00Z")
    metodos = [u.rsplit("/", 1)[1] for u, _ in s.llamadas]
    assert metodos == ["sendMessage", "sendLocation"]
    assert s.llamadas[1][1]["latitude"] == b1.lat


def test_telegram_con_error_de_red_no_lanza(b1):
    tg = Telegram("TOKEN", "CHAT", sesion=SesionFalsa(fallar=True))
    assert tg.enviar_alerta(b1, "rojo", 92.0, "2026-11-28T23:40:00Z") is False


def test_telegram_sin_configurar_no_llama_a_la_red(b1):
    s = SesionFalsa()
    assert Telegram("", "", sesion=s).enviar_alerta(b1, "rojo", 90, "2026-11-28T23:40:00Z") is False
    assert s.llamadas == []


def test_mensaje_en_espanol_con_datos(b1):
    m = formatear_mensaje(b1, "rojo", 92.0, "2026-11-28T23:40:00Z")
    assert b1.nombre in m and "#1" in m and "92.0%" in m
    assert "17:40:00" in m  # 23:40 UTC = 17:40 en Honduras
