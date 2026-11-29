"""Publica lecturas falsas de los basureros de ejemplo por MQTT.
Ejecutar desde la raíz del repo:  python -m simulador.simulador [opciones]"""
import argparse
import json
import os
import random
import sys
import time
from datetime import datetime, timezone

from dotenv import load_dotenv

from backend.db import BASUREROS_EJEMPLO

NIVELES_INICIALES = {1: 20.0, 2: 45.0, 3: 60.0}
TICKS_LLENO_ANTES_DE_VACIAR = 3


def topico(bid: int) -> str:
    return f"ciudadlimpia/basurero/{bid}/nivel"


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
    a = p.parse_args()
    if a.intervalo < 1:
        p.error("--intervalo debe ser >= 1 s (el ts tiene resolución de segundos)")

    niveles = dict(NIVELES_INICIALES)
    llenos = {b.id: 0 for b in BASUREROS_EJEMPLO}
    rondas = 0
    host = os.getenv("MQTT_HOST", "localhost")
    puerto = int(os.getenv("MQTT_PORT", "1883"))
    cli = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    try:
        cli.connect(host, puerto)
    except OSError as e:
        raise SystemExit(f"No se pudo conectar al broker MQTT {host}:{puerto}: {e}")
    cli.loop_start()
    print(f"Publicando en {host}:{puerto} cada {a.intervalo}s (Ctrl+C para salir)")
    try:
        while True:
            for b in BASUREROS_EJEMPLO:
                if b.id == a.silencio:
                    continue
                if b.id == a.falla:
                    payload, etiqueta = mensaje_invalido(b, rondas), "INVÁLIDA"
                else:
                    paso = random.uniform(5, 9) if a.rapido else random.uniform(0.3, 1.0)
                    niveles[b.id] = min(100.0, niveles[b.id] + paso)
                    if niveles[b.id] >= 98:
                        llenos[b.id] += 1
                        if llenos[b.id] > TICKS_LLENO_ANTES_DE_VACIAR:
                            niveles[b.id], llenos[b.id] = 5.0, 0  # el camión vació el basurero
                    bateria = max(3.3, 4.1 - rondas * 0.002)
                    payload = mensaje_valido(b, niveles[b.id], bateria)
                    etiqueta = f"{niveles[b.id]:.1f}%"
                cli.publish(topico(b.id), payload)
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
