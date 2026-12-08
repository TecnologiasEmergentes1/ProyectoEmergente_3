"""Bot interactivo de Telegram por long polling: botones "Enviar a recolectar" y
"Confirmar vaciado manual", y comandos. Solo atiende a los chats autorizados."""
import json
import logging
import threading
from datetime import datetime, timezone

from backend import alertas, estados
from backend.telegram import (ACCION_ENVIAR, ACCION_MANUAL, ACCION_VIEJA,
                              hora_corta, hora_local)

log = logging.getLogger("bot")

_ICONO = {estados.VERDE: "🟢", estados.AMARILLO: "🟡", estados.ROJO: "🔴"}

SIN_ACCESO = "No tenés acceso a este bot"
COMANDOS = [
    ("estado", "Último nivel de cada basurero"),
    ("criticos", "Basureros en rojo"),
    ("pendientes", "Recolecciones pendientes"),
    ("ayuda", "Cómo usar el bot"),
    ("start", "Iniciar el bot"),
]


def topico_recoleccion(basurero_id: int) -> str:
    return f"ciudadlimpia/basurero/{basurero_id}/recoleccion"


def _duracion(segundos: float) -> str:
    horas, minutos = divmod(int(segundos // 60), 60)
    return f"{horas} h {minutos} min" if horas else f"{minutos} min"


class Bot:
    def __init__(self, tg, db, motor, esperas=(5, 10, 20, 30), publicar=None):
        """publicar(topico, payload): envía por MQTT la orden de recolección."""
        self.tg, self.db, self.motor = tg, db, motor
        self.publicar = publicar
        self._rechazados: set = set()  # chats a los que ya se les respondió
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

    def texto_pendientes(self) -> str:
        pendientes = self.db.asignaciones_pendientes()
        if not pendientes:
            return "✅ No hay recolecciones pendientes."
        ahora = self.motor.reloj()
        lineas = ["Recolecciones pendientes:"]
        for a in pendientes:
            b = self.db.obtener_basurero(a.basurero_id)
            nombre = b.nombre if b else "desconocido"
            desde = datetime.fromisoformat(a.ts_asignado)
            lineas.append(
                f"🚛 {nombre} (#{a.basurero_id}): hace "
                f"{_duracion((ahora - desde).total_seconds())} "
                f"(desde las {hora_corta(desde)}, por {a.asignado_por})")
        return "\n".join(lineas)

    def texto_ayuda(self) -> str:
        lineas = ["Ciudad Limpia: monitoreo de basureros.", ""]
        lineas += [f"/{c}: {d}" for c, d in COMANDOS if c != "start"]
        lineas += ["", "En las alertas, tocá «🚛 Enviar a recolectar» para avisar a "
                   "la cuadrilla. El sensor confirma el vaciado."]
        return "\n".join(lineas)

    # ---- manejo de updates ----
    def procesar_update(self, upd: dict) -> None:
        if "callback_query" in upd:
            self._callback(upd["callback_query"])
        elif "message" in upd:
            self._mensaje(upd["message"])

    def _rechazar(self, chat_id, callback_id=None) -> None:
        """Chat sin permiso: WARNING siempre, respuesta solo la primera vez."""
        if chat_id is None:
            return
        log.warning("Acceso denegado al chat_id %s", chat_id)
        if chat_id in self._rechazados:
            return
        self._rechazados.add(chat_id)
        if callback_id is None:
            self.tg.enviar_texto(chat_id, SIN_ACCESO)
        else:
            self.tg.responder_callback(callback_id, SIN_ACCESO)

    def _mensaje(self, msg: dict) -> None:
        chat_id = msg.get("chat", {}).get("id")
        if not self.tg.autorizado(chat_id):
            self._rechazar(chat_id)
            return
        texto = (msg.get("text") or "").strip()
        if not texto.startswith("/"):
            return
        comando = texto.split()[0].split("@")[0].lower()  # "/estado@MiBot" -> "/estado"
        respuestas = {
            "/estado": self.texto_estado, "/criticos": self.texto_criticos,
            "/pendientes": self.texto_pendientes, "/ayuda": self.texto_ayuda,
            "/start": self.texto_ayuda}
        if comando in respuestas:
            self.tg.enviar_texto(chat_id, respuestas[comando]())

    def _callback(self, cb: dict) -> None:
        msg = cb.get("message") or {}
        chat_id = msg.get("chat", {}).get("id")
        if not self.tg.autorizado(chat_id):
            self._rechazar(chat_id, cb.get("id"))
            return
        accion, _, resto = (cb.get("data") or "").partition(":")
        if accion not in (ACCION_ENVIAR, ACCION_MANUAL, ACCION_VIEJA):
            return
        try:
            bid = int(resto)
        except ValueError:
            return
        basurero = self.db.obtener_basurero(bid)
        if basurero is None:
            self.tg.responder_callback(cb["id"], "Basurero desconocido")
            return
        quien = (cb.get("from") or {}).get("first_name") or "un usuario"
        if accion == ACCION_ENVIAR:
            self._enviar_a_recolectar(cb["id"], msg, basurero, quien)
        elif accion == ACCION_MANUAL:
            self._confirmar_manual(cb["id"], msg, basurero, quien)
        else:
            self.tg.responder_callback(
                cb["id"], "Este botón ya no se usa: el sensor confirma el vaciado")
            self._quitar_boton(msg)

    def _enviar_a_recolectar(self, callback_id, msg, basurero, quien) -> None:
        resultado, asignacion, nivel = self.motor.asignar_recoleccion(
            basurero, quien, msg["chat"]["id"])
        if resultado == alertas.YA_VACIO:
            self.tg.responder_callback(
                callback_id, f"No hace falta: el basurero está en {nivel:.0f} %")
            self._quitar_boton(msg)
            return
        asignado = datetime.fromisoformat(asignacion.ts_asignado)
        if resultado == alertas.YA_PENDIENTE:
            self.tg.responder_callback(
                callback_id, f"Ya fue enviado a recolectar a las {hora_corta(asignado)}")
            self._quitar_boton(msg)
            return
        self.tg.responder_callback(callback_id, "Enviado a recolectar 🚛")
        self._agregar_linea(
            msg, f"🚛 Enviado a recolectar por {quien} a las {hora_corta(asignado)}")
        self._publicar_orden(basurero.id, asignacion.id, asignado)
        self.tg.enviar_orden(basurero, nivel, quien)

    def _publicar_orden(self, basurero_id, asignacion_id, ts: datetime) -> None:
        if self.publicar is None:
            return
        payload = json.dumps({
            "id": basurero_id, "asignacion_id": asignacion_id,
            "ts": ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
        try:
            self.publicar(topico_recoleccion(basurero_id), payload)
        except Exception:
            log.exception("No se pudo publicar la orden del basurero %s", basurero_id)

    def _confirmar_manual(self, callback_id, msg, basurero, quien) -> None:
        resultado = self.motor.confirmar_vaciado_manual(basurero, msg["chat"]["id"])
        if resultado == alertas.SIN_FALLA:
            # El botón se deja: sirve si la falla vuelve (p. ej. tras un reinicio).
            self.tg.responder_callback(
                callback_id, "El sensor no está en falla: él confirma el vaciado")
            return
        if resultado == alertas.YA_REGISTRADO:
            self.tg.responder_callback(callback_id, "Ya registrado ✅")
            self._quitar_boton(msg)
            return
        self.tg.responder_callback(callback_id, "Vaciado registrado ✅")
        hora = hora_corta(self.motor.reloj())
        self._agregar_linea(
            msg, f"✅ Vaciado confirmado manualmente por {quien} a las {hora}")

    def _quitar_boton(self, msg: dict) -> None:
        if msg.get("message_id") is not None:
            self.tg.quitar_botones(msg["chat"]["id"], msg["message_id"])

    def _agregar_linea(self, msg: dict, linea: str) -> None:
        """Añade una línea al mensaje original; al editar sin reply_markup se va
        el botón. Telegram no manda el texto de mensajes muy viejos: en ese caso
        solo se quita el botón, para no borrar su contenido."""
        if msg.get("message_id") is None or not msg.get("text"):
            self._quitar_boton(msg)
            return
        self.tg.editar_texto(msg["chat"]["id"], msg["message_id"],
                             f"{msg['text']}\n{linea}")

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
        registrados = self.tg.registrar_comandos(COMANDOS)
        while not detener.is_set():
            try:
                ok = self.sondear_una_vez()
            except Exception:
                log.exception("Error inesperado en el sondeo")
                ok = False
            if ok:
                fallos = 0
                if not registrados:  # no había red al arrancar
                    registrados = self.tg.registrar_comandos(COMANDOS)
                continue
            espera = self.esperas[min(fallos, len(self.esperas) - 1)]
            fallos += 1
            log.warning("getUpdates falló (red/API); reintento #%d en %s s",
                        fallos, espera)
            detener.wait(espera)
