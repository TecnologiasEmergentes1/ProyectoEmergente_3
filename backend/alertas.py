"""Lógica de alertas. El reloj y el notificador se inyectan, así que se puede
probar sin MQTT, sin Telegram y sin esperar tiempo real."""
import json
import logging
import os
import threading
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from backend import estados
from backend.telegram import hora_corta

log = logging.getLogger("alertas")

AMARILLO, ROJO = estados.AMARILLO, estados.ROJO
SIN_COMUNICACION, SENSOR_FALLA = "sin_comunicacion", "sensor_falla"
RECORDATORIO = "recordatorio"
BATERIA_BAJA = "bateria_baja"
BATERIA_BAJA_POR_DEFECTO_V = 3.3

# Resultados de asignar_recoleccion
CREADA, YA_PENDIENTE, YA_VACIO = "creada", "ya_pendiente", "ya_vacio"
# Resultados de confirmar_vaciado_manual
CONFIRMADO, YA_REGISTRADO, SIN_FALLA = "confirmado", "ya_registrado", "sin_falla"


def umbral_bateria_baja() -> float:
    """BATERIA_BAJA_V del entorno (voltios); 3.3 si falta o no es un número."""
    crudo = os.getenv("BATERIA_BAJA_V", "").strip()
    if not crudo:
        return BATERIA_BAJA_POR_DEFECTO_V
    try:
        valor = float(crudo)
    except ValueError:
        valor = float("nan")
    if not valor > 0:  # también descarta nan e inf negativo
        log.warning("BATERIA_BAJA_V=%r no es válida; se usa %s V",
                    crudo, BATERIA_BAJA_POR_DEFECTO_V)
        return BATERIA_BAJA_POR_DEFECTO_V
    return valor


def ahora_utc() -> datetime:
    return datetime.now(timezone.utc)


def topico_recoleccion(basurero_id: int) -> str:
    return f"ciudadlimpia/basurero/{basurero_id}/recoleccion"


def topico_cancelacion(basurero_id: int) -> str:
    return f"ciudadlimpia/basurero/{basurero_id}/cancelacion"


def _payload_orden(asignacion, ts: datetime) -> str:
    return json.dumps({
        "id": asignacion.basurero_id, "asignacion_id": asignacion.id,
        "ts": ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})


def texto_transcurrido(segundos: float) -> str:
    """'25 segundos', '12 minutos' o '2 horas y 5 minutos'."""
    def contar(n, unidad):
        return f"{n} {unidad}" if n == 1 else f"{n} {unidad}s"

    total = int(segundos)
    if total < 60:
        return contar(total, "segundo")
    horas, minutos = divmod(total // 60, 60)
    if not horas:
        return contar(minutos, "minuto")
    if not minutos:
        return contar(horas, "hora")
    return f"{contar(horas, 'hora')} y {contar(minutos, 'minuto')}"


@dataclass
class _Estado:
    nivel_previo: float | None = None
    amarillo_avisado: bool = False
    ultimo_rojo: datetime | None = None
    invalidas: int = 0
    falla_avisada: bool = False
    bateria_avisada: bool = False
    ultimo_reporte: datetime | None = None
    sin_com_avisado: bool = False


class MotorAlertas:
    def __init__(self, db, notificador, reloj=ahora_utc,
                 repetir_rojo=timedelta(minutes=60),
                 limite_silencio=timedelta(minutes=30),
                 fallas_max=3,
                 ventana_vaciado=timedelta(minutes=5),
                 plazo_recordatorio=timedelta(minutes=60),
                 publicar=None, bateria_baja_v: float | None = None):
        """publicar(topico, payload, retain): salida MQTT; no debe bloquear.
        bateria_baja_v: alerta si bateria_v queda POR DEBAJO de este voltaje
        (None = BATERIA_BAJA_V del entorno, 3.3 V por defecto)."""
        self.db = db
        self.notificador = notificador
        self.reloj = reloj
        self.repetir_rojo = repetir_rojo
        self.limite_silencio = limite_silencio
        self.fallas_max = fallas_max
        self.ventana_vaciado = ventana_vaciado
        self.plazo_recordatorio = plazo_recordatorio
        self.publicar = publicar
        self.bateria_baja_v = (umbral_bateria_baja() if bateria_baja_v is None
                               else bateria_baja_v)
        self._lock = threading.Lock()
        self._salida: deque = deque()  # mensajes de Telegram por enviar
        self._est: dict[int, _Estado] = {}
        # Línea base: un basurero que nunca reporta se detecta 30 min tras el arranque.
        arranque = reloj()
        for b in db.listar_basureros():
            self._est[b.id] = _Estado(nivel_previo=db.ultimo_nivel(b.id),
                                      ultimo_reporte=arranque)

    def _st(self, bid: int) -> _Estado:
        if bid not in self._est:
            self._est[bid] = _Estado(nivel_previo=self.db.ultimo_nivel(bid),
                                     ultimo_reporte=self.reloj())
        return self._est[bid]

    @contextmanager
    def _bloqueo(self):
        """Lock del motor. Los mensajes encolados dentro se envían al soltarlo:
        Telegram puede tardar segundos y no debe frenar a los botones."""
        try:
            with self._lock:
                yield
        finally:
            self._vaciar_salida()

    def _vaciar_salida(self):
        while True:
            with self._lock:
                if not self._salida:
                    return
                envio, args = self._salida.popleft()
            try:
                envio(*args)
            except Exception:
                log.exception("Falló el notificador; se continúa")

    def _emitir(self, basurero, tipo, nivel_pct, ts_aviso: str, bateria_v=None):
        self.db.registrar_alerta(basurero.id, tipo, nivel_pct,
                                 self.reloj().isoformat())
        log.info("Alerta %s basurero %s nivel=%s", tipo, basurero.id, nivel_pct)
        args = (basurero, tipo, nivel_pct, ts_aviso)
        if bateria_v is not None:  # solo la alerta de batería lo lleva
            args += (bateria_v,)
        self._salida.append((self.notificador.enviar_alerta, args))

    def _avisar(self, texto: str):
        log.info("Aviso: %s", texto)
        self._salida.append((self.notificador.enviar_aviso, (texto,)))

    # ---- MQTT ----
    def _publicar(self, topico: str, payload: str, retain: bool):
        if self.publicar is None:
            return
        try:
            self.publicar(topico, payload, retain)
        except Exception:
            log.exception("No se pudo publicar en %s", topico)

    def _sincronizar_orden(self, bid: int):
        """Deja retenido en el broker lo que dice la BD: la orden pendiente, o
        vacío (que borra el retenido). Sin lock."""
        a = self.db.asignacion_pendiente(bid)
        payload = ("" if a is None else
                   _payload_orden(a, datetime.fromisoformat(a.ts_asignado)))
        self._publicar(topico_recoleccion(bid), payload, True)

    def sincronizar_orden(self, bid: int):
        # Bajo el lock: un vaciado simultáneo no puede dejar retenida una orden vieja.
        with self._lock:
            self._sincronizar_orden(bid)

    # ---- lecturas válidas ----
    def procesar_lectura(self, basurero, lectura) -> list[str]:
        """Procesa una lectura ya validada y guardada. Devuelve tipos emitidos."""
        emitidas: list[str] = []
        with self._bloqueo():
            ahora = self.reloj()
            st = self._st(basurero.id)
            st.ultimo_reporte = ahora
            st.sin_com_avisado = False
            st.invalidas = 0
            st.falla_avisada = False

            vacio_con_orden = (
                lectura.nivel_pct <= estados.NIVEL_VACIO
                and self.db.asignacion_pendiente(basurero.id) is not None)
            if (vacio_con_orden
                    or estados.es_vaciado(st.nivel_previo, lectura.nivel_pct)):
                self._vaciado_por_sensor(basurero, ahora, st.nivel_previo,
                                         lectura.nivel_pct)
                # Los avisos se reinician aunque el registro se omita: la caída
                # de nivel es real.
                st.amarillo_avisado = False
                st.ultimo_rojo = None
            st.nivel_previo = lectura.nivel_pct

            # Batería: una sola alerta por debajo del umbral (estrictamente);
            # se rearma cuando el voltaje vuelve a ser >= umbral.
            if lectura.bateria_v < self.bateria_baja_v:
                if not st.bateria_avisada:
                    st.bateria_avisada = True
                    self._emitir(basurero, BATERIA_BAJA, lectura.nivel_pct,
                                 lectura.ts, lectura.bateria_v)
                    emitidas.append(BATERIA_BAJA)
            else:
                st.bateria_avisada = False

            estado = estados.estado_de(lectura.nivel_pct)
            if estado == estados.VERDE:
                st.amarillo_avisado = False
                st.ultimo_rojo = None
            elif estado == estados.AMARILLO:
                if not st.amarillo_avisado:
                    st.amarillo_avisado = True
                    self._emitir(basurero, AMARILLO, lectura.nivel_pct, lectura.ts)
                    emitidas.append(AMARILLO)
            else:  # rojo
                st.amarillo_avisado = True  # ya pasó por amarillo; no re-avisar al bajar
                toca = (st.ultimo_rojo is None
                        or ahora - st.ultimo_rojo >= self.repetir_rojo)
                if toca and not self._rojo_ya_atendido(basurero.id):
                    st.ultimo_rojo = ahora
                    self._emitir(basurero, ROJO, lectura.nivel_pct, lectura.ts)
                    emitidas.append(ROJO)
        return emitidas

    # ---- vaciados ----
    def _vaciado_reciente(self, bid: int, ahora: datetime) -> bool:
        """¿Hay un vaciado (manual o automático) dentro de la ventana? Sin lock."""
        ultimo = self.db.ultimo_vaciado_ts(bid)
        if ultimo is None:
            return False
        try:
            return ahora - datetime.fromisoformat(ultimo) < self.ventana_vaciado
        except ValueError:
            return False  # ts ilegible: no bloquea el registro

    def _registrar_vaciado(self, bid: int, ahora: datetime, origen: str,
                           chat_id=None):
        """Registra el vaciado y completa la asignación pendiente, si la hay.
        Sin lock. Devuelve la asignación completada (o None), o False si no se
        registró nada por la ventana de 5 minutos.

        La ventana no aplica con una asignación pendiente: como todo vaciado la
        completa, una pendiente es posterior al último vaciado, así que este es
        otro distinto. Omitirlo la dejaría pendiente para siempre."""
        pendiente = self.db.asignacion_pendiente(bid)
        if pendiente is None and self._vaciado_reciente(bid, ahora):
            return False
        vaciado_id = self.db.registrar_vaciado(bid, ahora.isoformat(), chat_id,
                                               origen=origen)
        if pendiente is not None:
            self.db.completar_asignacion(pendiente.id, ahora.isoformat(), vaciado_id)
        return pendiente

    def _vaciado_por_sensor(self, basurero, ahora, antes, despues: float):
        asignacion = self._registrar_vaciado(basurero.id, ahora, "automatico")
        if asignacion is False:
            log.info("Vaciado automático de basurero %s omitido: ya hay uno en los "
                     "últimos %s", basurero.id, self.ventana_vaciado)
            return
        cambio = (f"a {despues:.0f} %" if antes is None
                  else f"de {antes:.0f} % a {despues:.0f} %")
        detalle = f"Basurero {basurero.nombre} (#{basurero.id}), {cambio}"
        if asignacion is None:
            self._avisar(f"⚠️ Vaciado detectado sin asignación previa: {detalle}")
            return
        self._sincronizar_orden(basurero.id)  # borra la orden retenida
        desde = datetime.fromisoformat(asignacion.ts_asignado)
        self._avisar(f"✅ Vaciado confirmado por el sensor: {detalle}, "
                     f"{texto_transcurrido((ahora - desde).total_seconds())} "
                     "después de la asignación")

    def _rojo_ya_atendido(self, bid: int) -> bool:
        """Con una asignación pendiente la alerta roja no se repite. Se consulta
        la BD para que tampoco se repita tras reiniciar el servidor."""
        if self.db.asignacion_pendiente(bid) is None:
            return False
        return self.db.hay_alerta_desde(bid, ROJO,
                                        self.db.ultimo_vaciado_ts(bid) or "")

    # ---- asignaciones (botón "Enviar a recolectar") ----
    def asignar_recoleccion(self, basurero, asignado_por: str, chat_id):
        """Devuelve (resultado, asignación, nivel). resultado: CREADA,
        YA_PENDIENTE o YA_VACIO. YA_VACIO: con un nivel de 40 % o menos el sensor
        nunca podría confirmar el vaciado (botón de una alerta vieja)."""
        with self._lock:
            nivel = self.db.ultimo_nivel(basurero.id)
            pendiente = self.db.asignacion_pendiente(basurero.id)
            if pendiente is not None:
                return YA_PENDIENTE, pendiente, nivel
            if nivel is not None and nivel <= estados.SALTO_VACIADO:
                return YA_VACIO, None, nivel
            self.db.crear_asignacion(basurero.id, self.reloj().isoformat(),
                                     asignado_por, chat_id)
            return CREADA, self.db.asignacion_pendiente(basurero.id), nivel

    def cancelar_recoleccion(self, basurero):
        """Marca 'cancelada' la asignación pendiente y la devuelve (o None).
        Solo toca la BD; después hay que llamar a publicar_cancelacion."""
        with self._lock:
            pendiente = self.db.asignacion_pendiente(basurero.id)
            if pendiente is not None:
                self.db.cancelar_asignacion(pendiente.id)
            return pendiente

    def publicar_cancelacion(self, asignacion):
        """Avisa la cancelación (sin retener) y borra la orden retenida."""
        with self._lock:
            self._publicar(topico_cancelacion(asignacion.basurero_id),
                           _payload_orden(asignacion, self.reloj()), False)
            self._sincronizar_orden(asignacion.basurero_id)

    # ---- confirmación manual (solo con el sensor en falla) ----
    def confirmar_vaciado_manual(self, basurero, chat_id) -> str:
        """CONFIRMADO, YA_REGISTRADO o SIN_FALLA. Se pone nivel_previo en None
        para que la siguiente lectura (ya vacío) no cuente como otro vaciado."""
        with self._lock:
            st = self._st(basurero.id)
            if not st.falla_avisada:
                return SIN_FALLA
            if self._registrar_vaciado(basurero.id, self.reloj(), "manual",
                                       chat_id) is False:
                return YA_REGISTRADO
            st.amarillo_avisado = False
            st.ultimo_rojo = None
            st.nivel_previo = None
            return CONFIRMADO

    # ---- recordatorio de pendientes ----
    def revisar_pendientes(self) -> list[int]:
        """Un único recordatorio por asignación pasado el plazo, si el basurero
        sigue en amarillo o rojo. Devuelve los ids de basurero recordados."""
        recordados = []
        with self._bloqueo():
            ahora = self.reloj()
            for a in self.db.asignaciones_pendientes():
                desde = datetime.fromisoformat(a.ts_asignado)
                if ahora - desde < self.plazo_recordatorio:
                    continue
                if self.db.hay_alerta_desde(a.basurero_id, RECORDATORIO, a.ts_asignado):
                    continue
                nivel = self.db.ultimo_nivel(a.basurero_id)
                if nivel is None or estados.estado_de(nivel) == estados.VERDE:
                    continue
                b = self.db.obtener_basurero(a.basurero_id)
                if b is None:
                    continue
                self.db.registrar_alerta(b.id, RECORDATORIO, nivel, ahora.isoformat())
                self._avisar(f"⏰ Basurero {b.nombre} (#{b.id}) sigue pendiente de "
                             f"recolección desde las {hora_corta(desde)}")
                recordados.append(b.id)
        return recordados

    # ---- lecturas inválidas ----
    def lectura_invalida(self, basurero) -> list[str]:
        """Cuenta una lectura inválida; a la 3ª seguida, alerta técnica (una vez)."""
        with self._bloqueo():
            st = self._st(basurero.id)
            st.invalidas += 1
            if st.invalidas >= self.fallas_max and not st.falla_avisada:
                st.falla_avisada = True
                self._emitir(basurero, SENSOR_FALLA, None, self.reloj().isoformat())
                return [SENSOR_FALLA]
        return []

    # ---- silencio ----
    def revisar_silencio(self) -> list[tuple[int, str]]:
        emitidas = []
        with self._bloqueo():
            ahora = self.reloj()
            for b in self.db.listar_basureros():
                st = self._st(b.id)
                if (not st.sin_com_avisado
                        and ahora - st.ultimo_reporte >= self.limite_silencio):
                    st.sin_com_avisado = True
                    self._emitir(b, SIN_COMUNICACION, st.nivel_previo,
                                 ahora.isoformat())
                    emitidas.append((b.id, SIN_COMUNICACION))
        return emitidas
