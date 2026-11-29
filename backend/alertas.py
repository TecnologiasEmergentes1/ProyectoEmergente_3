"""Lógica de alertas. El reloj y el notificador se inyectan, así que se puede
probar sin MQTT, sin Telegram y sin esperar tiempo real."""
import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from backend import estados

log = logging.getLogger("alertas")

AMARILLO, ROJO = estados.AMARILLO, estados.ROJO
SIN_COMUNICACION, SENSOR_FALLA = "sin_comunicacion", "sensor_falla"


def ahora_utc() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class _Estado:
    nivel_previo: float | None = None
    amarillo_avisado: bool = False
    ultimo_rojo: datetime | None = None
    invalidas: int = 0
    falla_avisada: bool = False
    ultimo_reporte: datetime | None = None
    sin_com_avisado: bool = False


class MotorAlertas:
    def __init__(self, db, notificador, reloj=ahora_utc,
                 repetir_rojo=timedelta(minutes=60),
                 limite_silencio=timedelta(minutes=30),
                 fallas_max=3,
                 ventana_vaciado=timedelta(minutes=5)):
        self.db = db
        self.notificador = notificador
        self.reloj = reloj
        self.repetir_rojo = repetir_rojo
        self.limite_silencio = limite_silencio
        self.fallas_max = fallas_max
        self.ventana_vaciado = ventana_vaciado
        self._lock = threading.Lock()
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

    def _emitir(self, basurero, tipo, nivel_pct, ts_aviso: str):
        self.db.registrar_alerta(basurero.id, tipo, nivel_pct,
                                 self.reloj().isoformat())
        log.info("Alerta %s basurero %s nivel=%s", tipo, basurero.id, nivel_pct)
        try:
            self.notificador.enviar_alerta(basurero, tipo, nivel_pct, ts_aviso)
        except Exception:
            log.exception("Falló el notificador; se continúa")

    # ---- lecturas válidas ----
    def procesar_lectura(self, basurero, lectura) -> list[str]:
        """Procesa una lectura ya validada y guardada. Devuelve tipos emitidos."""
        emitidas: list[str] = []
        with self._lock:
            ahora = self.reloj()
            st = self._st(basurero.id)
            st.ultimo_reporte = ahora
            st.sin_com_avisado = False
            st.invalidas = 0
            st.falla_avisada = False

            if estados.es_vaciado(st.nivel_previo, lectura.nivel_pct):
                # Misma ventana de 5 min que el botón: no se duplica el registro,
                # pero los avisos sí se reinician (la caída de nivel es real).
                if self._vaciado_reciente(basurero.id, ahora):
                    log.info("Vaciado automático de basurero %s omitido: ya hay "
                             "uno en los últimos %s", basurero.id,
                             self.ventana_vaciado)
                else:
                    self.db.registrar_vaciado(basurero.id, ahora.isoformat(),
                                              origen="automatico")
                    log.info("Vaciado detectado en basurero %s (%.1f -> %.1f)",
                             basurero.id, st.nivel_previo, lectura.nivel_pct)
                st.amarillo_avisado = False
                st.ultimo_rojo = None
            st.nivel_previo = lectura.nivel_pct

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
                if st.ultimo_rojo is None or ahora - st.ultimo_rojo >= self.repetir_rojo:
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

    def hay_vaciado_reciente(self, basurero) -> bool:
        with self._lock:
            return self._vaciado_reciente(basurero.id, self.reloj())

    # ---- recolección confirmada a mano (botón de Telegram) ----
    def registrar_recoleccion(self, basurero, chat_id) -> bool:
        """Registra el vaciado manual y reinicia los avisos del basurero.
        Devuelve False (sin insertar nada) si ya hay un vaciado, manual o
        automático, en los últimos 5 minutos. Se pone nivel_previo en None para
        que la siguiente lectura (ya vacío) no cuente como otro vaciado."""
        with self._lock:
            ahora = self.reloj()
            if self._vaciado_reciente(basurero.id, ahora):
                return False
            st = self._st(basurero.id)
            self.db.registrar_vaciado(basurero.id, ahora.isoformat(), chat_id,
                                      origen="manual")
            st.amarillo_avisado = False
            st.ultimo_rojo = None
            st.nivel_previo = None
            return True

    # ---- lecturas inválidas ----
    def lectura_invalida(self, basurero) -> list[str]:
        """Cuenta una lectura inválida; a la 3ª seguida, alerta técnica (una vez)."""
        with self._lock:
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
        with self._lock:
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
