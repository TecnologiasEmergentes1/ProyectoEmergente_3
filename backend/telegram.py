"""Cliente de la Bot API de Telegram (requests directo).
Nunca lanza excepciones hacia afuera: si falla, registra el error y sigue."""
import logging
from datetime import datetime, timedelta, timezone

import requests

log = logging.getLogger("telegram")

HONDURAS = timezone(timedelta(hours=-6), "America/Tegucigalpa")
PREFIJO_RECOLECTADO = "recolectado:"

# Resultado de quitar_botones
BOTON_QUITADO, BOTON_AUSENTE, BOTON_ERROR = "quitado", "ausente", "error"
_IGNORADO = object()  # un 400 esperado que se trató como éxito silencioso

_TITULOS = {
    "amarillo": "🟡 AVISO: basurero llegando al límite",
    "rojo": "🔴 ALERTA: basurero lleno, requiere recolección",
    "sin_comunicacion": "📡 ALERTA TÉCNICA: basurero sin comunicación",
    "sensor_falla": "🛠️ ALERTA TÉCNICA: sensor con falla",
}


def hora_local(ts: str) -> str:
    try:
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(HONDURAS).strftime("%d/%m/%Y %H:%M:%S")
    except ValueError:
        return ts


def hora_corta(dt: datetime) -> str:
    """HH:MM en hora de Tegucigalpa."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(HONDURAS).strftime("%H:%M")


def formatear_mensaje(basurero, tipo: str, nivel_pct: float | None, ts: str) -> str:
    lineas = [
        _TITULOS.get(tipo, f"ALERTA ({tipo})"),
        f"Basurero: {basurero.nombre} (#{basurero.id})",
    ]
    if nivel_pct is not None:
        lineas.append(f"Nivel: {nivel_pct:.1f}%")
    if tipo in ("amarillo", "rojo"):
        lineas.append(f"Estado: {tipo.upper()}")
    lineas.append(f"Hora: {hora_local(ts)} (Tegucigalpa)")
    lineas.append(f"Ubicación: {basurero.lat:.5f}, {basurero.lon:.5f}")
    return "\n".join(lineas)


def teclado_recolectado(basurero_id: int) -> dict:
    return {"inline_keyboard": [[{
        "text": "✅ Recolectado",
        "callback_data": f"{PREFIJO_RECOLECTADO}{basurero_id}"}]]}


def _parsear_chats(valor: str) -> list[str]:
    return [c.strip() for c in (valor or "").split(",") if c.strip()]


class Telegram:
    def __init__(self, token: str, chat_id: str, sesion=requests, timeout: float = 10):
        """chat_id: uno o varios separados por coma. Son los chats que reciben
        las alertas y los únicos a los que el bot responde."""
        self.token = token
        self.chat_ids = _parsear_chats(chat_id)
        self.sesion = sesion
        self.timeout = timeout

    @property
    def configurado(self) -> bool:
        return bool(self.token and self.chat_ids)

    def autorizado(self, chat_id) -> bool:
        return str(chat_id) in self.chat_ids

    def _llamar(self, metodo: str, datos: dict, timeout: float | None = None,
                ignorar_400: str | None = None, aviso_400: str | None = None,
                log_fallos: bool = True):
        """POST a la Bot API. Devuelve el campo 'result' o None si falló.
        ignorar_400: texto que, si aparece en una respuesta 400, se trata como
        éxito silencioso (p. ej. "message is not modified").
        aviso_400: texto que, si aparece en una respuesta 400, se registra como
        WARNING (no ERROR) y la llamada devuelve None sin lanzar nada.
        log_fallos=False: el llamador se encarga de registrar el fallo."""
        url = f"https://api.telegram.org/bot{self.token}/{metodo}"
        try:
            r = self.sesion.post(url, json=datos, timeout=timeout or self.timeout)
            if r.status_code != 200:
                texto = getattr(r, "text", "") or ""
                if (r.status_code == 400 and ignorar_400
                        and ignorar_400 in texto.lower()):
                    return _IGNORADO
                if (r.status_code == 400 and aviso_400
                        and aviso_400 in texto.lower()):
                    log.warning("Telegram %s: %s", metodo, aviso_400)
                    return None
                if log_fallos:
                    log.error("Telegram %s respondió %s: %s", metodo,
                              r.status_code, texto[:200])
                return None
            try:
                cuerpo = r.json()
            except Exception:  # 200 sin JSON válido: el envío se da por bueno
                return True
            return cuerpo.get("result", True) if isinstance(cuerpo, dict) else True
        except Exception as e:  # red caída, timeout, JSON roto...
            # Solo el tipo de error: el mensaje de requests incluye la URL con el token.
            if log_fallos:
                log.error("Telegram %s falló: %s", metodo, type(e).__name__)
            return None

    # ---- alertas ----
    def enviar_alerta(self, basurero, tipo, nivel_pct, ts) -> bool:
        texto = formatear_mensaje(basurero, tipo, nivel_pct, ts)
        if not self.configurado:
            log.warning("Telegram no configurado; alerta solo en consola:\n%s", texto)
            return False
        todo_ok = True
        for chat in self.chat_ids:
            datos = {"chat_id": chat, "text": texto}
            if tipo == "rojo":
                datos["reply_markup"] = teclado_recolectado(basurero.id)
            ok = self._llamar("sendMessage", datos) is not None
            ok_loc = self._llamar("sendLocation", {
                "chat_id": chat, "latitude": basurero.lat,
                "longitude": basurero.lon}) is not None
            todo_ok = todo_ok and ok and ok_loc
        return todo_ok

    # ---- bot interactivo ----
    def enviar_texto(self, chat_id, texto: str) -> bool:
        return self._llamar("sendMessage", {"chat_id": chat_id, "text": texto}) is not None

    def responder_callback(self, callback_id: str, texto: str) -> bool:
        # "query is too old" (la pulsación caducó) es un WARNING, no un error.
        return self._llamar("answerCallbackQuery", {
            "callback_query_id": callback_id, "text": texto},
            aviso_400="query is too old") is not None

    def quitar_botones(self, chat_id, message_id) -> str:
        """BOTON_QUITADO, BOTON_AUSENTE (ya no había botón: 400 'message is not
        modified', silencioso) o BOTON_ERROR."""
        res = self._llamar("editMessageReplyMarkup", {
            "chat_id": chat_id, "message_id": message_id,
            "reply_markup": {"inline_keyboard": []}},
            ignorar_400="message is not modified")
        if res is _IGNORADO:
            return BOTON_AUSENTE
        return BOTON_ERROR if res is None else BOTON_QUITADO

    def editar_texto(self, chat_id, message_id, texto: str) -> bool:
        """Cambia el texto del mensaje (sin reply_markup, así que no hay botón)."""
        return self._llamar("editMessageText", {
            "chat_id": chat_id, "message_id": message_id, "text": texto},
            ignorar_400="message is not modified") is not None

    def obtener_updates(self, offset: int | None, espera_s: int = 30) -> list | None:
        """Long polling. Devuelve la lista de updates, o None si hubo error."""
        datos = {"timeout": espera_s,
                 "allowed_updates": ["message", "callback_query"]}
        if offset is not None:
            datos["offset"] = offset
        res = self._llamar("getUpdates", datos, timeout=espera_s + 10,
                           log_fallos=False)  # el Bot registra el WARNING y reintenta
        return res if isinstance(res, list) else None
