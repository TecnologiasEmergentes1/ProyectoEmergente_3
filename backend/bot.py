"""Bot interactivo de Telegram por long polling: botón "Recolectado" y los
comandos /estado y /criticos. Solo atiende a los chats autorizados."""
import logging
import threading

from backend import estados
from backend.telegram import (BOTON_AUSENTE, PREFIJO_RECOLECTADO,
                              hora_corta, hora_local)

log = logging.getLogger("bot")

_ICONO = {estados.VERDE: "🟢", estados.AMARILLO: "🟡", estados.ROJO: "🔴"}


class Bot:
    def __init__(self, tg, db, motor, esperas=(5, 10, 20, 30)):
        self.tg, self.db, self.motor = tg, db, motor
        self.esperas = esperas  # segundos entre reintentos; el último se mantiene
        self._offset: int | None = None

    # ---- comandos ----
    def texto_estado(self) -> str:
        lineas = ["Estado de los basureros:"]
        for b, nivel, ts in self.db.ultimas_lecturas():
            if nivel is None:
                lineas.append(f"⚪ {b.nombre} (#{b.id}): sin lecturas")
            else:
                est = estados.estado_de(nivel)
                lineas.append(f"{_ICONO[est]} {b.nombre} (#{b.id}): {nivel:.1f}% "
                              f"- {est.upper()} (últ. lectura {hora_local(ts)})")
        return "\n".join(lineas)

    def texto_criticos(self) -> str:
        rojos = [(b, n, ts) for b, n, ts in self.db.ultimas_lecturas()
                 if n is not None and estados.estado_de(n) == estados.ROJO]
        if not rojos:
            return "✅ No hay basureros en rojo."
        rojos.sort(key=lambda x: x[1], reverse=True)
        lineas = ["Basureros críticos (mayor a menor nivel):"]
        for b, n, ts in rojos:
            lineas.append(f"🔴 {b.nombre} (#{b.id}): {n:.1f}% "
                          f"(últ. lectura {hora_local(ts)})")
        return "\n".join(lineas)

    # ---- manejo de updates ----
    def procesar_update(self, upd: dict) -> None:
        if "callback_query" in upd:
            self._callback(upd["callback_query"])
        elif "message" in upd:
            self._mensaje(upd["message"])

    def _mensaje(self, msg: dict) -> None:
        chat_id = msg.get("chat", {}).get("id")
        if not self.tg.autorizado(chat_id):
            log.warning("Mensaje ignorado de chat no autorizado %s", chat_id)
            return
        texto = (msg.get("text") or "").strip()
        if not texto.startswith("/"):
            return
        comando = texto.split()[0].split("@")[0].lower()  # "/estado@MiBot" -> "/estado"
        if comando == "/estado":
            self.tg.enviar_texto(chat_id, self.texto_estado())
        elif comando == "/criticos":
            self.tg.enviar_texto(chat_id, self.texto_criticos())

    def _callback(self, cb: dict) -> None:
        msg = cb.get("message") or {}
        chat_id = msg.get("chat", {}).get("id")
        if not self.tg.autorizado(chat_id):
            log.warning("Botón ignorado de chat no autorizado %s", chat_id)
            return
        data = cb.get("data") or ""
        if not data.startswith(PREFIJO_RECOLECTADO):
            return
        try:
            bid = int(data[len(PREFIJO_RECOLECTADO):])
        except ValueError:
            return
        basurero = self.db.obtener_basurero(bid)
        if basurero is None:
            self.tg.responder_callback(cb["id"], "Basurero desconocido")
            return
        message_id = msg.get("message_id")
        # 1) Primero se quita el botón: es lo que evita la doble pulsación.
        #    Si ya no había botón, otra pulsación ya lo atendió.
        if message_id is not None:
            if self.tg.quitar_botones(chat_id, message_id) == BOTON_AUSENTE:
                self.tg.responder_callback(cb["id"], "Ya registrado ✅")
                return
        # 2) Se responde la pulsación (aunque caduque, el WARNING no frena nada).
        if self.motor.hay_vaciado_reciente(basurero):
            self.tg.responder_callback(cb["id"], "Ya registrado ✅")
            return
        self.tg.responder_callback(cb["id"], "Recolección registrada ✅")
        # 3) Se registra el vaciado y se actualiza el texto del mensaje.
        if not self.motor.registrar_recoleccion(basurero, chat_id):
            return  # otra pulsación se coló entre la consulta y el registro
        if message_id is not None:
            quien = (cb.get("from") or {}).get("first_name") or "un usuario"
            hora = hora_corta(self.motor.reloj())
            self.tg.editar_texto(chat_id, message_id,
                                 f"Vaciado registrado por {quien} a las {hora}")

    # ---- long polling ----
    def sondear_una_vez(self, espera_s: int = 30) -> bool:
        """Una vuelta de getUpdates. False si hubo error de red/API."""
        updates = self.tg.obtener_updates(self._offset, espera_s)
        if updates is None:
            return False
        for upd in updates:
            self._offset = upd["update_id"] + 1
            try:
                self.procesar_update(upd)
            except Exception:
                log.exception("Error procesando update %s", upd.get("update_id"))
        return True

    def correr(self, detener: threading.Event) -> None:
        """Bucle del hilo. Ante cualquier fallo reintenta con espera creciente
        (5, 10, 20, 30 s, y 30 s después); nunca termina salvo que se pida."""
        fallos = 0
        while not detener.is_set():
            try:
                ok = self.sondear_una_vez()
            except Exception:
                log.exception("Error inesperado en el sondeo")
                ok = False
            if ok:
                fallos = 0
                continue
            espera = self.esperas[min(fallos, len(self.esperas) - 1)]
            fallos += 1
            log.warning("getUpdates falló (red/API); reintento #%d en %s s",
                        fallos, espera)
            detener.wait(espera)
