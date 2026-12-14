"""Agente proactivo: un hilo revisa los datos y, si hace falta, propone una ruta a
los supervisores. Solo recomienda: la ruta queda pendiente hasta que la aprueben."""
import json
import logging
import os
import threading
from dataclasses import dataclass
from datetime import datetime, time, timedelta

from backend import agente, datos, estados
from backend.telegram import HONDURAS

log = logging.getLogger("proactivo")

ENCABEZADO = "🤖 Propuesta automática"


@dataclass(frozen=True)
class Config:
    activo: bool = False
    min_rojos: int = 2
    cooldown: timedelta = timedelta(minutes=30)
    hora_fija: time | None = None  # hora de Honduras
    revision_seg: int = 60


def _entero(nombre: str, por_defecto: int, minimo: int) -> int:
    crudo = os.getenv(nombre, "").strip()
    if not crudo:
        return por_defecto
    if crudo.isdecimal() and int(crudo) >= minimo:
        return int(crudo)
    log.warning("%s inválido; se usa %s", nombre, por_defecto)
    return por_defecto


def _hora(nombre: str) -> time | None:
    crudo = os.getenv(nombre, "").strip()
    if not crudo:
        return None
    try:
        return datetime.strptime(crudo, "%H:%M").time()
    except ValueError:
        log.warning("%s inválida (se espera HH:MM); se ignora", nombre)
        return None


def leer_config() -> Config:
    return Config(
        activo=os.getenv("AGENTE_PROACTIVO", "").strip() == "1",
        min_rojos=_entero("AGENTE_MIN_ROJOS", 2, 1),
        cooldown=timedelta(minutes=_entero("AGENTE_COOLDOWN_MIN", 30, 0)),
        hora_fija=_hora("AGENTE_HORA_FIJA"),
        revision_seg=_entero("AGENTE_REVISION_SEG", 60, 1))


class AgenteProactivo:
    def __init__(self, bot, config: Config):
        self.bot, self.db, self.config = bot, bot.db, config
        self.reloj = bot.motor.reloj
        self.detener = threading.Event()
        self._anterior = self.reloj()  # arrancar pasada la hora fija no la dispara
        self._hilo = None

    def iniciar(self, detener: threading.Event) -> "AgenteProactivo":
        self.detener = detener
        self._hilo = threading.Thread(target=self._correr, name="agente-proactivo",
                                      daemon=True)
        self._hilo.start()
        return self

    def esperar_cierre(self, plazo: float) -> bool:
        """True si el hilo terminó (hay que activar `detener` antes)."""
        if self._hilo is None:
            return True
        self._hilo.join(plazo)
        return not self._hilo.is_alive()

    def _correr(self):
        while not self.detener.wait(self.config.revision_seg):
            try:
                self.revisar()
            except Exception:
                log.exception("Error en la revisión del agente proactivo")

    def _toca_hora_fija(self, anterior: datetime, ahora: datetime) -> bool:
        """¿Se cruzó la hora fija entre la revisión anterior y esta?"""
        if self.config.hora_fija is None:
            return False
        objetivo = datetime.combine(ahora.astimezone(HONDURAS).date(),
                                    self.config.hora_fija, HONDURAS)
        return anterior < objetivo <= ahora

    def _bloqueo(self, ahora: datetime) -> str | None:
        """Motivo anti-spam para no proponer ahora, o None."""
        if self.db.hay_ruta_pendiente():
            return "hay una ruta pendiente"
        ultima = self.db.ultima_ruta()
        if ultima and ahora - datos.fecha(ultima.ts_propuesta) < self.config.cooldown:
            return "no pasó el tiempo mínimo desde la última propuesta"
        return None

    def _sin_cambios(self, orden: list[int], por_id: dict) -> bool:
        """True si las paradas son las de la última ruta decidida y desde que se
        propuso ninguna se vació ni cambió de color."""
        ruta = self.db.ultima_ruta_decidida()
        if ruta is None or set(json.loads(ruta.orden_json)) != set(orden):
            return False
        colores = json.loads(ruta.detalle_json or "{}").get("colores", {})
        for bid in orden:
            if self.db.hay_vaciado_desde(bid, ruta.ts_propuesta):
                return False
            antes = colores.get(str(bid))
            if antes and antes != estados.estado_de(por_id[bid]["nivel_pct"]):
                return False
        return True

    def revisar(self) -> int | None:
        """Una revisión. Devuelve el id de la ruta propuesta, o None."""
        anterior, ahora = self._anterior, self.reloj()
        self._anterior = ahora
        basureros = datos.basureros(self.db, ahora)
        rojos = sum(
            not b["pendiente"] and b["nivel_pct"] is not None
            and estados.estado_de(b["nivel_pct"]) == estados.ROJO for b in basureros)
        a_la_hora = self._toca_hora_fija(anterior, ahora)
        if rojos < self.config.min_rojos and not a_la_hora:
            return None
        motivo = self._bloqueo(ahora)
        if motivo is None:
            # Sin IA: solo para saber las paradas antes de consultar al modelo.
            orden = agente.proponer_ruta(basureros, con_ia=False)["orden"]
            if not orden:
                motivo = "no hay paradas"
            elif self._sin_cambios(orden, {b["id"]: b for b in basureros}):
                motivo = "mismas paradas que la última ruta decidida, sin cambios"
        if motivo is not None:
            log.log(logging.INFO if a_la_hora else logging.DEBUG,
                    "Sin propuesta automática: %s", motivo)
            return None
        preparada = self.bot.preparar_ruta(basureros)
        if self.detener.is_set() or not preparada["orden"]:
            return None
        ruta_id = self.bot.enviar_propuesta(
            preparada, self.bot.tg.chat_ids, None, ENCABEZADO,
            # Se repite bajo el lock: pudo haber un /ruta mientras tanto.
            condicion=lambda: self._bloqueo(self.reloj()) is None)
        if ruta_id is not None:
            log.info("Propuesta automática: ruta #%s", ruta_id)
        return ruta_id
