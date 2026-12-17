"""Cola de salida para envíos a Telegram.

Un hilo trabajador envía en orden lo que otros hilos encolan, con reintentos.
Quien encola no espera a la red, así el bot/MQTT no se bloquea por Telegram.
"""

import logging
import queue
import threading
import time

log = logging.getLogger("cola")


class LimiteTasa(Exception):
    """Telegram respondió 429: hay que esperar `retry_after` segundos."""

    def __init__(self, retry_after: float):
        super().__init__(f"429, retry_after={retry_after}")
        self.retry_after = retry_after


class ErrorRed(Exception):
    """Fallo de red o del servidor: el envío se puede reintentar."""


class ColaSalida:
    """Ejecuta tareas de envío en serie y en segundo plano."""

    def __init__(self, esperas_red=(1, 2, 4), esperar=None):
        """Configura la cola.

        - esperas_red: segundos antes de cada reintento por error de red.
          Su longitud define el máximo de reintentos.
        - esperar(segundos): función de espera inyectable para tests.
          Debe devolver True si hay que abandonar.
        """
        self.esperas_red = esperas_red
        self._detener = threading.Event()
        self._esperar = esperar or self._detener.wait
        self._cola: queue.Queue = queue.Queue()
        self._hilo = threading.Thread(target=self._trabajar, name="cola-salida", daemon=True)

    def iniciar(self) -> "ColaSalida":
        """Inicia el hilo trabajador y devuelve la propia cola."""
        self._hilo.start()
        return self

    def encolar(self, *tareas) -> None:
        """Encola una secuencia de tareas para ejecutar en orden.

        Cada tarea es una función sin argumentos que puede lanzar `LimiteTasa`
        o `ErrorRed`. Las tareas de una misma llamada salen seguidas.
        """
        self._cola.put(tareas)

    def _trabajar(self):
        while True:
            tareas = self._cola.get()
            try:
                if tareas is None or self._detener.is_set():
                    return
                for tarea in tareas:
                    self._ejecutar(tarea)
            finally:
                self._cola.task_done()

    def _ejecutar(self, tarea):
        fallos_red = 0
        while not self._detener.is_set():
            try:
                tarea()
                return
            except LimiteTasa as exc:
                # 429: no cuenta como fallo de red, solo respeta el retry_after.
                log.warning("Telegram pide esperar %s s", exc.retry_after)
                if self._esperar(exc.retry_after):
                    return
            except ErrorRed as exc:
                if fallos_red >= len(self.esperas_red):
                    log.error("Envío descartado tras %d reintentos: %s", fallos_red, exc)
                    return
                espera = self.esperas_red[fallos_red]
                fallos_red += 1
                log.warning("Fallo de envío (%s); reintento #%d en %s s", exc, fallos_red, espera)
                if self._esperar(espera):
                    return
            except Exception:
                log.exception("Error inesperado al enviar; se descarta")
                return

    def cerrar(self, plazo: float = 5) -> bool:
        """Espera a vaciar la cola y detiene el hilo.

        Devuelve False si quedó algo sin enviar dentro del plazo.
        """
        limite = time.monotonic() + plazo
        with self._cola.all_tasks_done:
            while self._cola.unfinished_tasks:
                restante = limite - time.monotonic()
                if restante <= 0:
                    break
                self._cola.all_tasks_done.wait(restante)
            sin_enviar = self._cola.unfinished_tasks

        self._detener.set()
        self._cola.put(None)

        if sin_enviar:
            log.warning("Se cierra con %d envíos sin completar", sin_enviar)
        return not sin_enviar
