"""Bot interactivo de Telegram por long polling: botones "Enviar a recolectar" y
"Confirmar vaciado manual", rutas (/ruta), preguntas (/pregunta) y comandos. Solo
atiende a los chats autorizados."""
import json
import logging
import threading
from datetime import datetime

from backend import agente, alertas, datos, estados, preguntas
from backend.telegram import (ACCION_APROBAR, ACCION_ENVIAR, ACCION_MANUAL,
                              ACCION_RECHAZAR, ACCION_VIEJA, hora_corta,
                              hora_local, teclado_ruta)

log = logging.getLogger("bot")

_ICONO = {estados.VERDE: "🟢", estados.AMARILLO: "🟡", estados.ROJO: "🔴"}

SIN_ACCESO = "No tenés acceso a este bot"
SIN_RUTA = "No hay basureros que necesiten recolección"
ERROR_RUTA = ("😕 No pude armar la ruta en este momento. Probá de nuevo en un rato; "
              "mientras tanto, /criticos muestra los basureros llenos.")
MAX_RESUMEN = 1000
SOLO_SUPERVISOR = "Solo el supervisor puede usar /pregunta"
USO_PREGUNTA = "Uso: /pregunta <texto>"
OCUPADO = "Todavía estoy respondiendo tu pregunta anterior"
COMANDOS = [
    ("estado", "Último nivel de cada basurero"),
    ("criticos", "Basureros en rojo"),
    ("pendientes", "Recolecciones pendientes"),
    ("cancelar", "Cancelar una recolección: /cancelar <id_basurero>"),
    ("ruta", "Proponer una ruta de recolección"),
    ("pregunta", "Preguntar al agente (supervisor): /pregunta <texto>"),
    ("ayuda", "Cómo usar el bot"),
    ("start", "Iniciar el bot"),
]


def _duracion(segundos: float) -> str:
    horas, minutos = divmod(int(segundos // 60), 60)
    return f"{horas} h {minutos} min" if horas else f"{minutos} min"


def _tiene_coordenadas(d: dict) -> bool:
    return d["lat"] is not None and d["lon"] is not None


def _nivel(d: dict) -> str:
    return "sin lecturas" if d["nivel_pct"] is None else f"{d['nivel_pct']:.1f}%"


def _lineas_ruta(propuesta: dict, por_id: dict) -> list[str]:
    """Paradas numeradas y distancia total."""
    tipos = propuesta.get("tipos") or {}
    lineas = []
    for n, bid in enumerate(propuesta["orden"], 1):
        d = por_id[bid]
        tipo = f" · {tipos[bid]}" if bid in tipos else ""
        ubicacion = (f"{d['lat']:.5f}, {d['lon']:.5f}" if _tiene_coordenadas(d)
                     else "sin coordenadas")
        pronostico = d.get("pronostico")  # el mismo texto que recibe la IA
        pronostico = f"   Pronóstico: {pronostico}\n" if pronostico else ""
        lineas.append(f"{n}. {d['nombre']} (#{bid})\n"
                      f"   Nivel: {_nivel(d)}{tipo}\n{pronostico}"
                      f"   Ubicación: {ubicacion}")
    km = propuesta.get("distancia_km")
    if km is not None:
        lineas += ["", f"Distancia total estimada: {km:.2f} km (en línea recta)"]
    return lineas


def _lineas_fuera(propuesta: dict, por_id: dict) -> list[str]:
    fuera = propuesta.get("fuera") or []
    if not fuera:
        return []
    lineas = ["", "Amarillos que quedan fuera:"]
    for f in fuera:
        d = por_id[f["id"]]
        lineas.append(f"- {d['nombre']} (#{d['id']}), {_nivel(d)}: {f['motivo']}")
    return lineas


def _enlace_mapa(propuesta: dict, por_id: dict) -> str | None:
    """Google Maps: entrada, paradas y salida. None si no hay entrada o salida."""
    entrada, salida = propuesta.get("entrada"), propuesta.get("salida")
    if not entrada or not salida:
        return None
    paradas = [(d["lat"], d["lon"]) for d in (por_id[i] for i in propuesta["orden"])
               if _tiene_coordenadas(d)]
    return "https://www.google.com/maps/dir/" + "/".join(
        f"{lat:.5f},{lon:.5f}" for lat, lon in [entrada, *paradas, salida])


class Bot:
    def __init__(self, tg, db, motor, esperas=(5, 10, 20, 30)):
        self.tg, self.db, self.motor = tg, db, motor
        self._rechazados: set = set()  # chats a los que ya se les respondió
        self.esperas = esperas  # segundos entre reintentos; el último se mantiene
        self._lock_ruta = threading.Lock()  # /ruta y el agente proactivo
        self._preguntando: dict = {}  # chat -> hilo de su /pregunta en curso
        self._offset: int | None = None

    # ---- comandos ----
    def texto_estado(self) -> str:
        lineas = ["Estado de los basureros:"]
        ahora = self.motor.reloj()
        for b, nivel, ts in self.db.ultimas_lecturas():
            if nivel is None:
                lineas.append(f"⚪ {b.nombre} (#{b.id}): sin lecturas")
            else:
                est = estados.estado_de(nivel)
                lineas.append(f"{_ICONO[est]} {b.nombre} (#{b.id}): {nivel:.1f}% "
                              f"- {est.upper()} (últ. lectura {hora_local(ts)})\n"
                              f"   Pronóstico: "
                              f"{datos.pronostico_de(self.db, b.id, nivel, ahora)}\n"
                              f"   Batería: {self._texto_bateria(b.id)}")
        return "\n".join(lineas)

    def _texto_bateria(self, bid: int) -> str:
        v = self.db.ultima_bateria(bid)
        if v is None:
            return "sin datos"
        baja = " 🔋 BAJA" if v < self.motor.bateria_baja_v else ""
        return f"{v:.2f} V{baja}"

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
        """Chat sin permiso: WARNING siempre, respuesta solo la primera vez (las
        pulsaciones siguientes se contestan sin texto)."""
        texto = ""
        if chat_id is not None:
            log.warning("Acceso denegado al chat_id %s", chat_id)
            if chat_id not in self._rechazados:
                self._rechazados.add(chat_id)
                texto = SIN_ACCESO
        if callback_id is not None:
            self.tg.responder_callback(callback_id, texto)
        elif texto:
            self.tg.enviar_texto(chat_id, texto)

    def _mensaje(self, msg: dict) -> None:
        chat_id = msg.get("chat", {}).get("id")
        if not self.tg.autorizado(chat_id):
            self._rechazar(chat_id)
            return
        texto = (msg.get("text") or "").strip()
        if not texto.startswith("/"):
            return
        comando, *args = texto.split()
        comando = comando.split("@")[0].lower()  # "/estado@MiBot" -> "/estado"
        if comando == "/ruta":
            self._proponer_ruta(chat_id)
            return
        if comando == "/cancelar":
            self._cancelar(chat_id, args, msg)
            return
        if comando == "/pregunta":
            partes = texto.split(maxsplit=1)
            self._pregunta(chat_id, partes[1] if len(partes) > 1 else "")
            return
        respuestas = {
            "/estado": self.texto_estado, "/criticos": self.texto_criticos,
            "/pendientes": self.texto_pendientes, "/ayuda": self.texto_ayuda,
            "/start": self.texto_ayuda}
        if comando in respuestas:
            self.tg.enviar_texto(chat_id, respuestas[comando]())

    def _cancelar(self, chat_id, args: list[str], msg: dict) -> None:
        try:
            [bid] = [int(a.lstrip("#")) for a in args]
        except ValueError:
            self.tg.enviar_texto(chat_id, "Uso: /cancelar <id_basurero>")
            return
        basurero = self.db.obtener_basurero(bid)
        if basurero is None:
            self.tg.enviar_texto(chat_id, f"No existe el basurero #{bid}")
            return
        asignacion = self.motor.cancelar_recoleccion(basurero)
        nombre = f"{basurero.nombre} (#{basurero.id})"
        if asignacion is None:
            self.tg.enviar_texto(
                chat_id, f"No hay una recolección pendiente para {nombre}")
            return
        self.motor.publicar_cancelacion(asignacion)
        quien = (msg.get("from") or {}).get("first_name") or "un usuario"
        hora = hora_corta(datetime.fromisoformat(asignacion.ts_asignado))
        # A alertas y cuadrilla: quien iba en camino tiene que enterarse.
        self.tg.enviar_aviso(f"❌ Recolección cancelada por {quien}: Basurero "
                             f"{nombre}, enviada a las {hora}")

    # ---- preguntas ----
    def _pregunta(self, chat_id, pregunta: str) -> None:
        if not self.tg.es_supervisor(chat_id):
            self.tg.enviar_texto(chat_id, SOLO_SUPERVISOR)
            return
        if not pregunta:
            self.tg.enviar_texto(chat_id, USO_PREGUNTA)
            return
        anterior = self._preguntando.get(chat_id)
        if anterior is not None and anterior.is_alive():
            self.tg.enviar_texto(chat_id, OCUPADO)
            return

        def contestar():
            self.tg.enviar_texto(
                chat_id, preguntas.responder(pregunta, self.db, self.motor.reloj))

        # En otro hilo: los botones y comandos siguen respondiendo.
        hilo = threading.Thread(target=contestar, name="pregunta", daemon=True)
        self._preguntando[chat_id] = hilo
        hilo.start()

    def esperar_preguntas(self, plazo: float = 5) -> None:
        for hilo in list(self._preguntando.values()):
            hilo.join(plazo)

    # ---- rutas ----
    def _datos_para_ruta(self) -> list[dict]:
        return datos.basureros(self.db, self.motor.reloj())

    def preparar_ruta(self, basureros: list[dict]) -> dict:
        """Propuesta validada y lista para enviar; lanza si proponer_ruta falla o
        responde mal. No guarda ni envía nada."""
        propuesta = agente.proponer_ruta(basureros)
        orden, resumen = propuesta["orden"], propuesta["resumen"]
        por_id = {d["id"]: d for d in basureros}
        if not (isinstance(orden, list) and isinstance(resumen, str)
                and all(type(i) is int and i in por_id for i in orden)
                and len(set(orden)) == len(orden)):
            raise ValueError(f"propuesta con formato inválido: {propuesta!r}")
        return {
            "orden": orden, "resumen": resumen[:MAX_RESUMEN],
            "fuera": _lineas_fuera(propuesta, por_id),
            "paradas": _lineas_ruta(propuesta, por_id),
            "enlace": _enlace_mapa(propuesta, por_id) if orden else None,
            "detalle": {
                "colores": {str(i): estados.estado_de(por_id[i]["nivel_pct"])
                            for i in orden if por_id[i]["nivel_pct"] is not None},
                "fuera": propuesta.get("fuera") or []}}

    def enviar_propuesta(self, preparada: dict, chats, chat_id, encabezado: str = "",
                         condicion=None) -> int | None:
        """Guarda la ruta como pendiente y la manda a chats con los botones.
        condicion() se evalúa bajo el lock; si es False no se guarda ni se envía."""
        with self._lock_ruta:
            if condicion is not None and not condicion():
                return None
            ruta_id = self.db.crear_ruta(
                self.motor.reloj().isoformat(), preparada["orden"],
                preparada["resumen"], chat_id, preparada["detalle"])
        lineas = [f"🗺️ Ruta propuesta #{ruta_id}", *preparada["paradas"],
                  *preparada["fuera"], "", preparada["resumen"]]
        if encabezado:
            lineas.insert(0, encabezado)
        if preparada["enlace"]:
            lineas += ["", preparada["enlace"]]
        for chat in chats:
            self.tg.enviar_con_botones(chat, "\n".join(lineas), teclado_ruta(ruta_id))
        return ruta_id

    def _proponer_ruta(self, chat_id) -> None:
        try:
            preparada = self.preparar_ruta(self._datos_para_ruta())
        except Exception:
            log.exception("proponer_ruta falló")
            self.tg.enviar_texto(chat_id, ERROR_RUTA)
            return
        if not preparada["orden"]:
            self.tg.enviar_texto(chat_id, "\n".join([SIN_RUTA, *preparada["fuera"]]))
            return
        self.enviar_propuesta(preparada, [chat_id], chat_id)

    def _decidir_ruta(self, callback_id, msg, ruta_id, aprobar, quien) -> None:
        ahora = self.motor.reloj()
        estado = "aprobada" if aprobar else "rechazada"
        if not self.db.decidir_ruta(ruta_id, estado, quien, ahora.isoformat()):
            ruta = self.db.obtener_ruta(ruta_id)
            if ruta is None:
                self.tg.responder_callback(callback_id, "Ruta desconocida")
                return
            self.tg.responder_callback(
                callback_id, f"Esta ruta ya fue {ruta.estado} por {ruta.decidido_por}")
            self._quitar_boton(msg)
            return
        self.tg.responder_callback(callback_id, f"Ruta {estado}")
        hora = hora_corta(ahora)
        if not aprobar:
            self._agregar_linea(msg, f"\n❌ Rechazada por {quien} a las {hora}")
            return
        self._enviar_ruta(msg, self.db.obtener_ruta(ruta_id), quien, hora)

    def _enviar_ruta(self, msg, ruta, quien, hora) -> None:
        """Mismo flujo que "Enviar a recolectar", basurero por basurero."""
        enviados, omitidos = [], []
        for bid in json.loads(ruta.orden_json):
            basurero = self.db.obtener_basurero(bid)
            if basurero is None:
                continue
            resultado, _asignacion, nivel = self.motor.asignar_recoleccion(
                basurero, quien, msg["chat"]["id"])
            if resultado == alertas.CREADA:
                self.motor.sincronizar_orden(bid)
                enviados.append((basurero, nivel))
            elif resultado == alertas.YA_PENDIENTE:
                omitidos.append((basurero, "ya tenía una recolección pendiente"))
            else:
                omitidos.append((basurero, f"ya está en {nivel:.0f} %"))
        lineas = [f"\n✅ Aprobada por {quien} a las {hora}"]
        if enviados:
            lineas.append("Enviados: " + ", ".join(
                f"{n}. {b.nombre} (#{b.id})" for n, (b, _) in enumerate(enviados, 1)))
        else:
            lineas.append("No se envió ningún basurero")
        lineas += [f"Omitido: {b.nombre} (#{b.id}), {motivo}" for b, motivo in omitidos]
        self._agregar_linea(msg, "\n".join(lineas))
        for n, (basurero, nivel) in enumerate(enviados, 1):
            self.tg.enviar_orden(basurero, nivel, quien, f"{n} de {len(enviados)}")

    # Cada pulsación: consulta rápida a la BD, answerCallbackQuery y, recién
    # después, ediciones, MQTT y avisos.
    def _callback(self, cb: dict) -> None:
        callback_id = cb.get("id")
        msg = cb.get("message") or {}
        chat_id = msg.get("chat", {}).get("id")
        if not self.tg.autorizado(chat_id):
            self._rechazar(chat_id, callback_id)
            return
        accion, _, resto = (cb.get("data") or "").partition(":")
        try:
            numero = int(resto)  # id de basurero, o de ruta
        except ValueError:
            numero = None
        quien = (cb.get("from") or {}).get("first_name") or "un usuario"
        if accion in (ACCION_APROBAR, ACCION_RECHAZAR) and numero is not None:
            if not self.tg.es_supervisor(chat_id):
                # Los botones se dejan para que el supervisor pueda decidir.
                self.tg.responder_callback(
                    callback_id, "Solo el supervisor puede aprobar rutas")
                return
            self._decidir_ruta(callback_id, msg, numero,
                               accion == ACCION_APROBAR, quien)
            return
        bid = numero
        if accion not in (ACCION_ENVIAR, ACCION_MANUAL, ACCION_VIEJA) or bid is None:
            self.tg.responder_callback(callback_id, "")
            return
        basurero = self.db.obtener_basurero(bid)
        if basurero is None:
            self.tg.responder_callback(callback_id, "Basurero desconocido")
            return
        if accion == ACCION_ENVIAR:
            self._enviar_a_recolectar(callback_id, msg, basurero, quien)
        elif accion == ACCION_MANUAL:
            self._confirmar_manual(callback_id, msg, basurero, quien)
        else:
            self.tg.responder_callback(
                callback_id, "Este botón ya no se usa: el sensor confirma el vaciado")
            self._quitar_boton(msg)

    def _enviar_a_recolectar(self, callback_id, msg, basurero, quien) -> None:
        resultado, asignacion, nivel = self.motor.asignar_recoleccion(
            basurero, quien, msg["chat"]["id"])
        if resultado == alertas.YA_VACIO:
            self.tg.responder_callback(
                callback_id, f"No hace falta: el basurero está en {nivel:.0f} %")
            self._quitar_boton(msg)
            return
        hora = hora_corta(datetime.fromisoformat(asignacion.ts_asignado))
        if resultado == alertas.YA_PENDIENTE:
            self.tg.responder_callback(
                callback_id, f"Ya fue enviado a recolectar a las {hora}")
            self._quitar_boton(msg)
            return
        self.tg.responder_callback(callback_id, "Enviado a recolectar 🚛")
        self.motor.sincronizar_orden(basurero.id)
        self._agregar_linea(msg, f"🚛 Enviado a recolectar por {quien} a las {hora}")
        self.tg.enviar_orden(basurero, nivel, quien)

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
        self.motor.sincronizar_orden(basurero.id)  # borra la orden retenida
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
