"""Simulador de basureros (respaldo para demos sin hardware).

Publica lecturas MQTT periódicas para los basureros de ejemplo.

Modos disponibles:
- ciclo: sube hasta llenarse y luego se vacía (por defecto)
- fijo: mantiene un nivel constante
- aleatorio: varía el nivel al azar

Opciones útiles:
- --invalido: cada 5 mensajes envía uno mal formado (prueba validación)
- --falla: deja de publicar (prueba alerta por silencio)
- --vaciar: fuerza un vaciado en la próxima lectura

Ejecutar desde la raíz del repo:
    python -m simulador.simulador
"""
import argparse
import json
import os
import random
import re
import sys
import time
from datetime import datetime, timezone

from dotenv import load_dotenv

from backend.db import BASUREROS_EJEMPLO
from backend.validacion import prefijo_mqtt

NIVELES_INICIALES = {1: 20.0, 2: 45.0, 3: 60.0, 4: 30.0, 5: 50.0}
# Con --demo: tres rojos (norte, sur y medio) y dos amarillos que no son urgentes.
NIVELES_DEMO = {1: 95.0, 2: 98.0, 3: 92.0, 4: 73.0, 5: 75.0}
TICKS_LLENO_ANTES_DE_VACIAR = 3  # solo con --auto-vaciar
ESPERA_CAMION_S = (10, 30)
ESPERA_CAMION_RAPIDO_S = (3, 8)
NIVEL_VACIADO = (0, 8)


def topico_nivel(bid: int, prefijo: str | None = None) -> str:
    return f"{prefijo or prefijo_mqtt()}/basurero/{bid}/nivel"


def topico(bid: int, prefijo: str | None = None) -> str:
    # compat
    return topico_nivel(bid, prefijo)


def topico_ordenes(prefijo: str | None = None) -> str:
    return f"{prefijo or prefijo_mqtt()}/basurero/+/recoleccion"


def topico_cancelaciones(prefijo: str | None = None) -> str:
    return f"{prefijo or prefijo_mqtt()}/basurero/+/cancelacion"


def _patron_orden(prefijo: str | None = None) -> re.Pattern[str]:
    p = re.escape(prefijo or prefijo_mqtt())
    return re.compile(rf"^{p}/basurero/(\d+)/recoleccion$")


def _patron_cancelacion(prefijo: str | None = None) -> re.Pattern[str]:
    p = re.escape(prefijo or prefijo_mqtt())
    return re.compile(rf"^{p}/basurero/(\d+)/cancelacion$")


# Compatibilidad (prefijo por defecto)
TOPICO_ORDENES = topico_ordenes("ciudadlimpia")
TOPICO_CANCELACIONES = topico_cancelaciones("ciudadlimpia")
_TOPICO_ORDEN = _patron_orden("ciudadlimpia")
_TOPICO_CANCELACION = _patron_cancelacion("ciudadlimpia")


def _ahora() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def mensaje_valido(b, nivel: float, bateria: float) -> str:
    distancia = round(b.altura_cm * (1 - nivel / 100), 1)
    return json.dumps({
        "id": b.id, "nivel_pct": round(nivel, 1), "distancia_cm": distancia,
        "bateria_v": round(bateria, 2), "ts": _ahora()})


def mensaje_invalido(b, n: int) -> str:
    """Rota entre tipos de lectura inválida."""
    tipo = n % 3
    if tipo == 0:
        return '{"id": %d, "nivel_pct": ' % b.id  # JSON truncado
    if tipo == 1:
        return json.dumps({"id": b.id, "nivel_pct": 150.0, "distancia_cm": 10.0,
                           "bateria_v": 3.8, "ts": _ahora()})
    return json.dumps({"id": b.id, "nivel_pct": 50.0, "distancia_cm": -4.0,
                       "bateria_v": 3.8, "ts": _ahora()})


class Simulacion:
    """Niveles de los basureros, sin red. Se vacían solo cuando llega una orden
    de recolección (o solos al llenarse, con auto_vaciar)."""

    def __init__(self, rapido=False, auto_vaciar=False, reloj=time.monotonic,
                 azar=random, demo=False, prefijo=None):
        self.rapido, self.auto_vaciar = rapido, auto_vaciar
        self.reloj, self.azar = reloj, azar
        self.demo = demo  # niveles fijos: solo cambian cuando pasa el camión
        self.prefijo = prefijo or prefijo_mqtt()
        self._re_orden = _patron_orden(self.prefijo)
        self._re_cancelacion = _patron_cancelacion(self.prefijo)
        self.niveles = dict(NIVELES_DEMO if demo else NIVELES_INICIALES)
        self.llenos = {bid: 0 for bid in self.niveles}
        self.camiones: dict[int, float] = {}  # id -> momento en que llega

    def recibir_orden(self, topico_orden: str, payload: bytes) -> float | None:
        """Devuelve los segundos que tardará el camión, o None si se ignora
        (mensaje vacío, que solo borra el retenido; tema o basurero desconocido;
        o ya hay un camión en camino)."""
        m = self._re_orden.match(topico_orden)
        bid = int(m.group(1)) if m else None
        if not payload or bid not in self.niveles or bid in self.camiones:
            return None
        espera = self.azar.uniform(
            *(ESPERA_CAMION_RAPIDO_S if self.rapido else ESPERA_CAMION_S))
        self.camiones[bid] = self.reloj() + espera
        return espera

    def cancelar(self, topico_cancelacion_msg: str) -> bool:
        """True si había un camión en camino y se da la vuelta."""
        m = self._re_cancelacion.match(topico_cancelacion_msg)
        return bool(m) and self.camiones.pop(int(m.group(1)), None) is not None

    def avanzar(self, bid: int) -> float:
        """Nivel del basurero en esta ronda."""
        llegada = self.camiones.get(bid)
        if llegada is not None and self.reloj() >= llegada:
            self.camiones.pop(bid, None)  # otro hilo pudo cancelarlo
            self.niveles[bid] = self.azar.uniform(*NIVEL_VACIADO)
            self.llenos[bid] = 0
            return self.niveles[bid]
        if self.demo:
            return self.niveles[bid]
        paso = self.azar.uniform(5, 9) if self.rapido else self.azar.uniform(0.3, 1.0)
        self.niveles[bid] = min(100.0, self.niveles[bid] + paso)
        if self.auto_vaciar and self.niveles[bid] >= 98:
            self.llenos[bid] += 1
            if self.llenos[bid] > TICKS_LLENO_ANTES_DE_VACIAR:
                self.niveles[bid], self.llenos[bid] = 5.0, 0
        return self.niveles[bid]


def main():
    import paho.mqtt.client as mqtt

    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    load_dotenv()
    p = argparse.ArgumentParser(description="Simulador de basureros Ciudad Limpia")
    p.add_argument("--intervalo", type=float, default=5, help="segundos entre rondas")
    p.add_argument("--rapido", action="store_true",
                   help="el nivel sube rápido para ver alertas en minutos")
    p.add_argument("--falla", type=int, nargs="?", const=1, metavar="ID",
                   help="el basurero ID (por defecto 1) envía lecturas inválidas")
    p.add_argument("--silencio", type=int, metavar="ID",
                   help="el basurero ID deja de reportar")
    p.add_argument("--auto-vaciar", action="store_true",
                   help="los basureros llenos se vacían solos, sin orden")
    p.add_argument("--demo", action="store_true",
                   help="niveles fijos para mostrar la ruta (tres rojos, dos amarillos)")
    a = p.parse_args()
    if a.intervalo < 1:
        p.error("--intervalo debe ser >= 1 s (el ts tiene resolución de segundos)")

    prefijo = prefijo_mqtt()
    sim = Simulacion(rapido=a.rapido, auto_vaciar=a.auto_vaciar,
                     demo=a.demo, prefijo=prefijo)
    rondas = 0
    host = os.getenv("MQTT_HOST", "localhost")
    puerto = int(os.getenv("MQTT_PORT", "1883"))
    cli = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)

    def on_connect(c, _u, _f, rc, _p=None):
        if rc == 0:
            c.subscribe([(topico_ordenes(prefijo), 1), (topico_cancelaciones(prefijo), 1)])

    def on_message(_c, _u, msg):
        if sim.cancelar(msg.topic):
            print(f"  cancelación en {msg.topic}: el camión se da la vuelta")
            return
        espera = sim.recibir_orden(msg.topic, msg.payload)
        if espera is not None:
            print(f"  orden recibida en {msg.topic}: el camión llega en {espera:.0f} s")

    cli.on_connect = on_connect
    cli.on_message = on_message
    try:
        cli.connect(host, puerto)
    except OSError as e:
        raise SystemExit(f"No se pudo conectar al broker MQTT {host}:{puerto}: {e}")
    cli.loop_start()
    print(f"Publicando en {host}:{puerto} cada {a.intervalo}s (Ctrl+C para salir)")
    try:
        while True:
            for b in BASUREROS_EJEMPLO:
                # El nivel avanza aunque no se reporte: el camión llega igual.
                nivel = sim.avanzar(b.id)
                if b.id == a.silencio:
                    continue
                if b.id == a.falla:
                    payload, etiqueta = mensaje_invalido(b, rondas), "INVÁLIDA"
                else:
                    bateria = max(3.3, 4.1 - rondas * 0.002)
                    payload = mensaje_valido(b, nivel, bateria)
                    etiqueta = f"{nivel:.1f}%"
                cli.publish(topico_nivel(b.id, prefijo), payload)
                print(f"  basurero {b.id}: {etiqueta}")
            rondas += 1
            time.sleep(a.intervalo)
    except KeyboardInterrupt:
        print("Simulador detenido")
    finally:
        cli.loop_stop()
        cli.disconnect()


if __name__ == "__main__":
    main()
