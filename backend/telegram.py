"""Cliente de la Bot API de Telegram (requests directo).
Nunca lanza excepciones hacia afuera: si falla, registra el error y sigue.
Con una ColaSalida, los mensajes y ediciones se encolan en vez de enviarse en el
hilo que llama."""
import json
import logging
from datetime import datetime, timedelta, timezone
from functools import partial

import requests

from backend.cola import ErrorRed, LimiteTasa

log = logging.getLogger("telegram")

HONDURAS = timezone(timedelta(hours=-6), "America/Tegucigalpa")
# Acciones de los botones (callback_data = "accion:id_basurero")
ACCION_ENVIAR, ACCION_MANUAL = "enviar", "manual"
ACCION_VIEJA = "recolectado"  # botón anterior, aún visible en mensajes ya enviados

# Decisión de una ruta (callback_data = "accion:id_ruta")
ACCION_APROBAR, ACCION_RECHAZAR = "aprobar", "rechazar"

# Resultado de quitar_botones
BOTON_QUITADO, BOTON_AUSENTE, BOTON_ERROR = "quitado", "ausente", "error"
_IGNORADO = object()  # un 400 esperado que se trató como éxito silencioso

_TITULOS = {
    "amarillo": "🟡 AVISO: basurero llegando al límite",
    "rojo": "🔴 ALERTA: basurero lleno, requiere recolección",
    "sin_comunicacion": "📡 ALERTA TÉCNICA: basurero sin comunicación",
    "sensor_falla": "🛠️ ALERTA TÉCNICA: sensor con falla",
    "bateria_baja": "🔋 Batería baja",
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


def formatear_mensaje(basurero, tipo: str, nivel_pct: float | None, ts: str,
                      prediccion: str | None = None,
                      bateria_v: float | None = None) -> str:
    lineas = [
        _TITULOS.get(tipo, f"ALERTA ({tipo})"),
        f"Basurero: {basurero.nombre} (#{basurero.id})",
    ]
    if nivel_pct is not None:
        lineas.append(f"Nivel: {nivel_pct:.1f}%")
    if bateria_v is not None:
        lineas.append(f"Batería: {bateria_v:.2f} V")
    if tipo in ("amarillo", "rojo"):
        lineas.append(f"Estado: {tipo.upper()}")
    if prediccion:
        lineas.append(f"Pronóstico: {prediccion}")
    lineas.append(f"Hora: {hora_local(ts)} (Tegucigalpa)")
    lineas.append(f"Ubicación: {basurero.lat:.5f}, {basurero.lon:.5f}")
    return "\n".join(lineas)


_BOTONES = {
    "amarillo": ("🚛 Enviar a recolectar", ACCION_ENVIAR),
    "rojo": ("🚛 Enviar a recolectar", ACCION_ENVIAR),
    "sensor_falla": ("Confirmar vaciado manual", ACCION_MANUAL),
}


def teclado(tipo: str, basurero_id: int) -> dict | None:
    if tipo not in _BOTONES:
        return None
    texto, accion = _BOTONES[tipo]
    return {"inline_keyboard": [[{
        "text": texto, "callback_data": f"{accion}:{basurero_id}"}]]}


def _retry_after(respuesta) -> float:
    try:
        return float(json.loads(respuesta.text)["parameters"]["retry_after"])
    except Exception:
        return 1.0


def teclado_ruta(ruta_id: int) -> dict:
    return {"inline_keyboard": [[
        {"text": "✅ Aprobar y enviar",
         "callback_data": f"{ACCION_APROBAR}:{ruta_id}"},
        {"text": "❌ Rechazar", "callback_data": f"{ACCION_RECHAZAR}:{ruta_id}"}]]}


def _parsear_chats(valor: str) -> list[str]:
    return [c.strip() for c in (valor or "").split(",") if c.strip()]


class Telegram:
    def __init__(self, token: str, chat_id: str, sesion=requests, timeout: float = 10,
                 cuadrilla_chat_id: str = "", cola=None, predecir=None):
        """chat_id: uno o varios separados por coma; reciben las alertas.
        cuadrilla_chat_id: reciben las órdenes de recolección (si está vacío,
        van a chat_id). El bot solo atiende a los chats de estas dos listas.
        predecir(basurero_id, nivel_pct) -> pronóstico para las alertas."""
        self.token = token
        self.chat_ids = _parsear_chats(chat_id)
        self.cuadrilla_ids = _parsear_chats(cuadrilla_chat_id) or self.chat_ids
        self.sesion = sesion
        self.timeout = timeout
        self.cola = cola  # None: todo se envía en el momento
        self.predecir = predecir

    @property
    def configurado(self) -> bool:
        return bool(self.token and self.chat_ids)

    def autorizado(self, chat_id) -> bool:
        return self.es_supervisor(chat_id) or str(chat_id) in self.cuadrilla_ids

    def es_supervisor(self, chat_id) -> bool:
        """Chats de TELEGRAM_CHAT_ID: los únicos que deciden las rutas."""
        return str(chat_id) in self.chat_ids

    def _llamar(self, metodo: str, datos: dict, timeout: float | None = None,
                ignorar_400: str | None = None, aviso_400: str | None = None,
                log_fallos: bool = True, reintentable: bool = False):
        """POST a la Bot API. Devuelve el campo 'result' o None si falló.
        ignorar_400: texto que, si aparece en una respuesta 400, se trata como
        éxito silencioso (p. ej. "message is not modified").
        aviso_400: texto que, si aparece en una respuesta 400, se registra como
        WARNING (no ERROR) y la llamada devuelve None sin lanzar nada.
        log_fallos=False: el llamador se encarga de registrar el fallo.
        reintentable=True: ante un 429 lanza LimiteTasa y ante un fallo de red o
        un 5xx lanza ErrorRed, para que la cola reintente."""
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
                if reintentable and r.status_code == 429:
                    raise LimiteTasa(_retry_after(r))
                if reintentable and r.status_code >= 500:
                    raise ErrorRed(f"{metodo} respondió {r.status_code}")
                if log_fallos:
                    log.error("Telegram %s respondió %s: %s", metodo,
                              r.status_code, texto[:200])
                return None
            try:
                cuerpo = r.json()
            except Exception:  # 200 sin JSON válido: el envío se da por bueno
                return True
            return cuerpo.get("result", True) if isinstance(cuerpo, dict) else True
        except (LimiteTasa, ErrorRed):
            raise
        except Exception as e:  # red caída, timeout, JSON roto...
            # Solo el tipo de error: el mensaje de requests incluye la URL con el token.
            if reintentable:
                raise ErrorRed(f"{metodo}: {type(e).__name__}") from None
            if log_fallos:
                log.error("Telegram %s falló: %s", metodo, type(e).__name__)
            return None

    def _enviar(self, *llamadas, ignorar_400: str | None = None) -> list:
        """llamadas: (metodo, datos). Con cola se encolan juntas y se dan por
        buenas; sin cola se envían ya y devuelve el resultado de cada una."""
        if self.cola is None:
            return [self._llamar(m, d, ignorar_400=ignorar_400) for m, d in llamadas]
        self.cola.encolar(*[
            partial(self._llamar, m, d, ignorar_400=ignorar_400, reintentable=True)
            for m, d in llamadas])
        return [True] * len(llamadas)

    # ---- alertas ----
    def enviar_alerta(self, basurero, tipo, nivel_pct, ts, bateria_v=None) -> bool:
        prediccion = None
        # Las alertas técnicas no la llevan: sin lecturas fiables no hay ritmo.
        if self.predecir and tipo in ("amarillo", "rojo"):
            try:
                prediccion = self.predecir(basurero.id, nivel_pct)
            except Exception:  # la alerta sale igual
                log.exception("No se pudo calcular la predicción")
        texto = formatear_mensaje(basurero, tipo, nivel_pct, ts, prediccion, bateria_v)
        if not self.configurado:
            log.warning("Telegram no configurado; alerta solo en consola:\n%s", texto)
            return False
        return self._enviar_con_ubicacion(self.chat_ids, basurero, texto,
                                          teclado(tipo, basurero.id))

    def _enviar_con_ubicacion(self, chats, basurero, texto, botones=None) -> bool:
        todo_ok = True
        for chat in chats:
            datos = {"chat_id": chat, "text": texto}
            if botones:
                datos["reply_markup"] = botones
            resultados = self._enviar(
                ("sendMessage", datos),
                ("sendLocation", {"chat_id": chat, "latitude": basurero.lat,
                                  "longitude": basurero.lon}))
            todo_ok = todo_ok and None not in resultados
        return todo_ok

    def enviar_orden(self, basurero, nivel_pct: float | None, asignado_por: str,
                     parada: str = "") -> bool:
        """Aviso a la cuadrilla con el basurero, su nivel y la ubicación.
        parada: p. ej. "1 de 3" cuando la orden es parte de una ruta."""
        nivel = "sin lecturas" if nivel_pct is None else f"{nivel_pct:.1f}%"
        texto = "\n".join([
            "🚛 Orden de recolección" + (f" · parada {parada}" if parada else ""),
            f"Basurero: {basurero.nombre} (#{basurero.id})",
            f"Nivel: {nivel}",
            f"Ubicación: {basurero.lat:.5f}, {basurero.lon:.5f}",
            f"Enviado por: {asignado_por}"])
        return self._enviar_con_ubicacion(self.cuadrilla_ids, basurero, texto)

    def enviar_aviso(self, texto: str) -> bool:
        """Seguimiento (confirmaciones y recordatorios): a los chats de alertas y
        a la cuadrilla, sin repetir."""
        if not self.configurado:
            log.warning("Telegram no configurado; aviso solo en consola:\n%s", texto)
            return False
        resultados = [self.enviar_texto(chat, texto) for chat in
                      dict.fromkeys(self.chat_ids + self.cuadrilla_ids)]
        return all(resultados)

    def registrar_comandos(self, comandos: list[tuple[str, str]]) -> bool:
        return self._llamar("setMyCommands", {"commands": [
            {"command": c, "description": d} for c, d in comandos]}) is not None

    # ---- bot interactivo ----
    def enviar_texto(self, chat_id, texto: str) -> bool:
        datos = {"chat_id": chat_id, "text": texto}
        return self._enviar(("sendMessage", datos))[0] is not None

    def enviar_con_botones(self, chat_id, texto: str, botones: dict) -> bool:
        datos = {"chat_id": chat_id, "text": texto, "reply_markup": botones}
        return self._enviar(("sendMessage", datos))[0] is not None

    def responder_callback(self, callback_id: str, texto: str) -> bool:
        # "query is too old" (la pulsación caducó) es un WARNING, no un error.
        return self._llamar("answerCallbackQuery", {
            "callback_query_id": callback_id, "text": texto},
            aviso_400="query is too old") is not None

    def quitar_botones(self, chat_id, message_id) -> str:
        """BOTON_QUITADO, BOTON_AUSENTE (ya no había botón: 400 'message is not
        modified', silencioso) o BOTON_ERROR. Con cola, BOTON_QUITADO al encolar."""
        [res] = self._enviar(("editMessageReplyMarkup", {
            "chat_id": chat_id, "message_id": message_id,
            "reply_markup": {"inline_keyboard": []}}),
            ignorar_400="message is not modified")
        if res is _IGNORADO:
            return BOTON_AUSENTE
        return BOTON_ERROR if res is None else BOTON_QUITADO

    def editar_texto(self, chat_id, message_id, texto: str) -> bool:
        """Cambia el texto del mensaje (sin reply_markup, así que no hay botón)."""
        datos = {"chat_id": chat_id, "message_id": message_id, "text": texto}
        return self._enviar(("editMessageText", datos),
                            ignorar_400="message is not modified")[0] is not None

    def obtener_updates(self, offset: int | None, espera_s: int = 30) -> list | None:
        """Long polling. Devuelve la lista de updates, o None si hubo error."""
        datos = {"timeout": espera_s,
                 "allowed_updates": ["message", "callback_query"]}
        if offset is not None:
            datos["offset"] = offset
        res = self._llamar("getUpdates", datos, timeout=espera_s + 10,
                           log_fallos=False)  # el Bot registra el WARNING y reintenta
        return res if isinstance(res, list) else None
