"""Envío de alertas por la Bot API de Telegram (requests directo).
Nunca lanza excepciones hacia afuera: si falla, registra el error y sigue."""
import logging
from datetime import datetime, timedelta, timezone

import requests

log = logging.getLogger("telegram")

HONDURAS = timezone(timedelta(hours=-6), "America/Tegucigalpa")

_TITULOS = {
    "amarillo": "🟡 AVISO: basurero llegando al límite",
    "rojo": "🔴 ALERTA: basurero lleno, requiere recolección",
    "sin_comunicacion": "📡 ALERTA TÉCNICA: basurero sin comunicación",
    "sensor_falla": "🛠️ ALERTA TÉCNICA: sensor con falla",
}


def _hora_local(ts: str) -> str:
    try:
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(HONDURAS).strftime("%d/%m/%Y %H:%M:%S")
    except ValueError:
        return ts


def formatear_mensaje(basurero, tipo: str, nivel_pct: float | None, ts: str) -> str:
    lineas = [
        _TITULOS.get(tipo, f"ALERTA ({tipo})"),
        f"Basurero: {basurero.nombre} (#{basurero.id})",
    ]
    if nivel_pct is not None:
        lineas.append(f"Nivel: {nivel_pct:.1f}%")
    if tipo in ("amarillo", "rojo"):
        lineas.append(f"Estado: {tipo.upper()}")
    lineas.append(f"Hora: {_hora_local(ts)} (Tegucigalpa)")
    lineas.append(f"Ubicación: {basurero.lat:.5f}, {basurero.lon:.5f}")
    return "\n".join(lineas)


class Telegram:
    def __init__(self, token: str, chat_id: str, sesion=requests, timeout: float = 10):
        self.token = token
        self.chat_id = chat_id
        self.sesion = sesion
        self.timeout = timeout

    @property
    def configurado(self) -> bool:
        return bool(self.token and self.chat_id)

    def _post(self, metodo: str, datos: dict) -> bool:
        url = f"https://api.telegram.org/bot{self.token}/{metodo}"
        try:
            r = self.sesion.post(url, json=datos, timeout=self.timeout)
            if r.status_code != 200:
                log.error("Telegram %s respondió %s: %s", metodo,
                          r.status_code, r.text[:200])
                return False
            return True
        except Exception as e:  # red caída, timeout, etc.
            # Solo el tipo de error: el mensaje de requests incluye la URL con el token.
            log.error("Telegram %s falló: %s", metodo, type(e).__name__)
            return False

    def enviar_alerta(self, basurero, tipo, nivel_pct, ts) -> bool:
        texto = formatear_mensaje(basurero, tipo, nivel_pct, ts)
        if not self.configurado:
            log.warning("Telegram no configurado; alerta solo en consola:\n%s", texto)
            return False
        ok = self._post("sendMessage", {"chat_id": self.chat_id, "text": texto})
        ok_loc = self._post("sendLocation", {
            "chat_id": self.chat_id, "latitude": basurero.lat,
            "longitude": basurero.lon})
        return ok and ok_loc
