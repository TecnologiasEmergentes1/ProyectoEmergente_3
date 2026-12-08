"""Cola de salida: un hilo trabajador envía en orden lo que otros hilos encolan,
con reintentos. Quien encola nunca espera a Telegram."""
import logging
import queue
import threading
import time

log = logging.getLogger("cola")


class LimiteTasa(Exception):
    """429: hay que esperar retry_after segundos antes de reintentar."""

    def __init__(self, retry_after: float):
        super().__init__(f"429, retry_after={retry_after}")
        self.retry_after = retry_after


class ErrorRed(Exception):
    """Fallo de red o del servidor: se puede reintentar."""


class ColaSalida:
    def __init__(self, esperas_red=(1, 2, 4), esperar=None):
        """esperas_red: segundos antes de cada reintento por error de red (su
        largo es el máximo de reintentos). esperar(segundos) -> True si hay que
        abandonar; por defecto, una pausa que se interrumpe al cerrar."""
        self.esperas_red = esperas_red
        self._detener = threading.Event()
        self._esperar = esperar or self._detener.wait
        self._cola: queue.Queue = queue.Queue()
        self._hilo = threading.Thread(target=self._trabajar, name="cola-salida",
                                      daemon=True)

    def iniciar(self) -> "ColaSalida":
        self._hilo.start()
        return self

    def encolar(self, *tareas) -> None:
        """Cada tarea es una función sin argumentos que puede lanzar LimiteTasa o
        ErrorRed. Las de una misma llamada salen seguidas, sin nada en medio."""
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
        fallos = 0
        while not self._detener.is_set():
            try:
                tarea()
                return
            except LimiteTasa as e:  # no cuenta como fallo de red
                log.warning("Telegram pide esperar %s s", e.retry_after)
                if self._esperar(e.retry_after):
                    return
            except ErrorRed as e:
                if fallos >= len(self.esperas_red):
                    log.error("Envío descartado tras %d reintentos: %s", fallos, e)
                    return
                espera = self.esperas_red[fallos]
                fallos += 1
                log.warning("Fallo de envío (%s); reintento #%d en %s s",
                            e, fallos, espera)
                if self._esperar(espera):
                    return
            except Exception:
                log.exception("Error inesperado al enviar; se descarta")
                return

    def cerrar(self, plazo: float = 5) -> bool:
        """Espera a que salga todo lo encolado, como mucho `plazo` segundos, y
        detiene el hilo. False si quedó algo sin enviar."""
        limite = time.monotonic() + plazo
        with self._cola.all_tasks_done:
            while self._cola.unfinished_tasks:
                resta = limite - time.monotonic()
                if resta <= 0:
                    break
                self._cola.all_tasks_done.wait(resta)
            sin_enviar = self._cola.unfinished_tasks
        self._detener.set()
        self._cola.put(None)
        if sin_enviar:
            log.warning("Se cierra con %d envíos sin completar", sin_enviar)
        return not sin_enviar
