"""Bot interactivo de Telegram por long polling: botones "Enviar a recolectar" y
"Confirmar vaciado manual", rutas (/ruta) y comandos. Solo atiende a los chats autorizados."""
import json
import logging
import threading
from datetime import datetime, timedelta, timezone

from backend import agente, alertas, estados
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
VENTANA_VELOCIDAD = timedelta(minutes=60)
TRAMO_MINIMO_S = 60  # con menos tiempo entre lecturas la velocidad es puro ruido
COMANDOS = [
    ("estado", "Último nivel de cada basurero"),
    ("criticos", "Basureros en rojo"),
    ("pendientes", "Recolecciones pendientes"),
    ("cancelar", "Cancelar una recolección: /cancelar <id_basurero>"),
    ("ruta", "Proponer una ruta de recolección"),
    ("ayuda", "Cómo usar el bot"),
    ("start", "Iniciar el bot"),
]


def _duracion(segundos: float) -> str:
    """Formatea una duración en minutos/horas para mensajes al usuario."""
    total_minutos = int(segundos // 60)
    horas, minutos = divmod(total_minutos, 60)
    if horas:
        return f"{horas} h {minutos} min"
    return f"{minutos} min"


def _fecha(ts: str) -> datetime:
    """ts ISO 8601 a datetime con zona; sin zona se asume UTC."""
    f = datetime.fromisoformat(ts)
    return f if f.tzinfo else f.replace(tzinfo=timezone.utc)


def _velocidad(lecturas: list[tuple[float, str]]) -> float | None:
    """Puntos de llenado por hora desde el último vaciado, mirando como mucho
    VENTANA_VELOCIDAD. lecturas: (nivel, ts) de la más nueva a la más vieja."""
    if not lecturas:
        return None
    nivel_final, ts_final = lecturas[0]
    fin = _fecha(ts_final)
    nivel_inicial, inicio = nivel_final, fin
    for nivel, ts in lecturas[1:]:
        f = _fecha(ts)
        if fin - f > VENTANA_VELOCIDAD or estados.es_vaciado(nivel, nivel_inicial):
            break
        nivel_inicial, inicio = nivel, f
    segundos = (fin - inicio).total_seconds()
    if segundos < TRAMO_MINIMO_S:
        return None
    return round((nivel_final - nivel_inicial) * 3600 / segundos, 1)


def _tiene_coordenadas(d: dict) -> bool:
    return d["lat"] is not None and d["lon"] is not None


def _nivel(d: dict) -> str:
    return "sin lecturas" if d["nivel_pct"] is None else f"{d['nivel_pct']:.1f}%"


def _lineas_ruta(propuesta: dict, por_id: dict) -> list[str]:
    """Construye las líneas de texto con las paradas en orden."""
    tipos = propuesta.get("tipos") or {}
    lineas: list[str] = []

    for numero, basurero_id in enumerate(propuesta["orden"], 1):
        datos = por_id[basurero_id]
        etiqueta_tipo = f" • {tipos[basurero_id]}" if basurero_id in tipos else ""
        ubicacion = (
            f"{datos['lat']:.5f}, {datos['lon']:.5f}"
            if _tiene_coordenadas(datos)
            else "sin coordenadas"
        )
        lineas.append(
            f"{numero}. {datos['nombre']} (#{basurero_id})\n"
            f"   Nivel: {_nivel(datos)}{etiqueta_tipo}\n"
            f"   Ubicación: {ubicacion}"
        )

    distancia_km = propuesta.get("distancia_km")
    if distancia_km is not None:
        lineas.extend(["", f"Distancia total estimada: {distancia_km:.2f} km (en línea recta)"])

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
    """Arma un enlace de Google Maps (entrada -> paradas -> salida)."""
    entrada = propuesta.get("entrada")
    salida = propuesta.get("salida")
    if not entrada or not salida:
        return None

    coordenadas_paradas = [
        (datos["lat"], datos["lon"])
        for datos in (por_id[basurero_id] for basurero_id in propuesta["orden"])
        if _tiene_coordenadas(datos)
    ]
    puntos = [entrada, *coordenadas_paradas, salida]
    return "https://www.google.com/maps/dir/" + "/".join(
        f"{lat:.5f},{lon:.5f}" for lat, lon in puntos
    )

class Bot:
    def __init__(self, tg, db, motor, esperas=(5, 10, 20, 30)):
        self.tg, self.db, self.motor = tg, db, motor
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

        # Comandos con lógica especial
        if comando == "/ruta":
            self._proponer_ruta(chat_id)
            return
        if comando == "/cancelar":
            self._cancelar(chat_id, args, msg)
            return

        respuestas_por_comando = {
            "/estado": self.texto_estado,
            "/criticos": self.texto_criticos,
            "/pendientes": self.texto_pendientes,
            "/ayuda": self.texto_ayuda,
            "/start": self.texto_ayuda,
        }
        accion = respuestas_por_comando.get(comando)
        if accion is not None:
            self.tg.enviar_texto(chat_id, accion())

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

    # ---- rutas ----
    def _datos_para_ruta(self) -> list[dict]:
        """Entrada de agente.proponer_ruta (el formato está en su docstring)."""
        ahora = self.motor.reloj()
        datos = []
        def minutos_desde(ts: str) -> int:
            return max(0, int((ahora - _fecha(ts)).total_seconds() // 60))

        for b, nivel, ts in self.db.ultimas_lecturas():
            desde = self.db.inicio_racha(b.id, estados.UMBRAL_ROJO)
            minutos = 0 if desde is None else minutos_desde(desde)
            datos.append({
                "id": b.id, "nombre": b.nombre, "lat": b.lat, "lon": b.lon,
                "nivel_pct": nivel, "bateria_v": self.db.ultima_bateria(b.id),
                "minutos_en_rojo": minutos,
                "pendiente": self.db.asignacion_pendiente(b.id) is not None,
                "antiguedad_min": None if ts is None else minutos_desde(ts),
                "velocidad_pct_h": _velocidad(self.db.lecturas_recientes(b.id))})
        return datos

    def _proponer_ruta(self, chat_id) -> None:
        try:
            datos = self._datos_para_ruta()
            propuesta = agente.proponer_ruta(datos)
            orden, resumen = propuesta["orden"], propuesta["resumen"]
            por_id = {d["id"]: d for d in datos}
            if not (isinstance(orden, list) and isinstance(resumen, str)
                    and all(type(i) is int and i in por_id for i in orden)
                    and len(set(orden)) == len(orden)):
                raise ValueError(f"propuesta con formato inválido: {propuesta!r}")
            fuera = _lineas_fuera(propuesta, por_id)
            detalle = _lineas_ruta(propuesta, por_id)
        except Exception:
            log.exception("proponer_ruta falló")
            self.tg.enviar_texto(chat_id, ERROR_RUTA)
            return
        if not orden:
            self.tg.enviar_texto(chat_id, "\n".join([SIN_RUTA, *fuera]))
            return
        resumen = resumen[:MAX_RESUMEN]
        ruta_id = self.db.crear_ruta(self.motor.reloj().isoformat(), orden,
                                     resumen, chat_id)
        lineas = [f"🗺️ Ruta propuesta #{ruta_id}", *detalle, *fuera, "", resumen]
        enlace = _enlace_mapa(propuesta, por_id)
        if enlace:
            lineas += ["", enlace]
        self.tg.enviar_con_botones(chat_id, "\n".join(lineas), teclado_ruta(ruta_id))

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
