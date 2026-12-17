"""Acceso a SQLite. Una sola conexión compartida protegida por un lock
(el callback MQTT y el hilo de revisión la usan a la vez)."""
import json
import sqlite3
import threading
from dataclasses import dataclass


@dataclass(frozen=True)
class Basurero:
    id: int
    nombre: str
    lat: float
    lon: float
    altura_cm: float


@dataclass(frozen=True)
class Asignacion:
    id: int
    basurero_id: int
    ts_asignado: str
    asignado_por: str
    chat_id: int | None
    estado: str  # 'pendiente', 'completada' o 'cancelada'
    ts_completado: str | None
    vaciado_id: int | None


_COLS_ASIGNACION = ("id, basurero_id, ts_asignado, asignado_por, chat_id, estado,"
                    " ts_completado, vaciado_id")


@dataclass(frozen=True)
class Ruta:
    id: int
    ts_propuesta: str
    orden_json: str
    resumen: str
    estado: str  # 'pendiente', 'aprobada' o 'rechazada'
    chat_id: int | None
    decidido_por: str | None
    ts_decision: str | None
    detalle_json: str | None = None  # {"colores": {...}, "fuera": [...]}


_COLS_RUTA = ("id, ts_propuesta, orden_json, resumen, estado, chat_id,"
              " decidido_por, ts_decision, detalle_json")


# Coordenadas SIMULADAS en Tegucigalpa (no son la ubicación real de esos lugares).
# El camión recorre de norte a sur la línea de longitud -87.19000.
BASUREROS_EJEMPLO = [
    Basurero(1, "Parque Central (Catedral)", 14.11000, -87.19000, 100.0),  # norte
    Basurero(2, "UNAH Ciudad Universitaria", 14.08200, -87.19000, 120.0),  # sur
    Basurero(3, "Parque La Leona", 14.09600, -87.19000, 80.0),             # medio
    Basurero(4, "Punto simulado cercano", 14.10300, -87.18861, 100.0),  # a 150 m
    Basurero(5, "Punto simulado lejano", 14.08900, -87.18165, 100.0),   # a 900 m
]

ESQUEMA = """
CREATE TABLE IF NOT EXISTS basureros(
    id INTEGER PRIMARY KEY, nombre TEXT NOT NULL,
    lat REAL NOT NULL, lon REAL NOT NULL, altura_cm REAL NOT NULL);
CREATE TABLE IF NOT EXISTS lecturas(
    id INTEGER PRIMARY KEY AUTOINCREMENT, basurero_id INTEGER NOT NULL,
    nivel_pct REAL NOT NULL, distancia_cm REAL NOT NULL,
    bateria_v REAL NOT NULL, ts TEXT NOT NULL,
    UNIQUE(basurero_id, ts));
CREATE TABLE IF NOT EXISTS alertas(
    id INTEGER PRIMARY KEY AUTOINCREMENT, basurero_id INTEGER NOT NULL,
    tipo TEXT NOT NULL, nivel_pct REAL, ts TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS vaciados(
    id INTEGER PRIMARY KEY AUTOINCREMENT, basurero_id INTEGER NOT NULL,
    ts TEXT NOT NULL, chat_id INTEGER,
    origen TEXT NOT NULL DEFAULT 'automatico');
CREATE TABLE IF NOT EXISTS asignaciones(
    id INTEGER PRIMARY KEY AUTOINCREMENT, basurero_id INTEGER NOT NULL,
    ts_asignado TEXT NOT NULL, asignado_por TEXT NOT NULL, chat_id INTEGER,
    estado TEXT NOT NULL DEFAULT 'pendiente'
        CHECK (estado IN ('pendiente', 'completada', 'cancelada')),
    ts_completado TEXT, vaciado_id INTEGER);
-- Como mucho una asignación pendiente por basurero.
CREATE UNIQUE INDEX IF NOT EXISTS una_pendiente_por_basurero
    ON asignaciones(basurero_id) WHERE estado = 'pendiente';
CREATE TABLE IF NOT EXISTS rutas(
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts_propuesta TEXT NOT NULL,
    orden_json TEXT NOT NULL, resumen TEXT NOT NULL,
    estado TEXT NOT NULL DEFAULT 'pendiente'
        CHECK (estado IN ('pendiente', 'aprobada', 'rechazada')),
    chat_id INTEGER, decidido_por TEXT, ts_decision TEXT, detalle_json TEXT);
"""


class BaseDatos:
    def __init__(self, ruta: str = ":memory:"):
        self._con = sqlite3.connect(ruta, check_same_thread=False)
        self._lock = threading.Lock()
        with self._lock:
            self._con.executescript(ESQUEMA)
            # Migración: bases creadas antes de existir chat_id.
            cols = [f[1] for f in self._con.execute("PRAGMA table_info(vaciados)")]
            if "chat_id" not in cols:
                self._con.execute("ALTER TABLE vaciados ADD COLUMN chat_id INTEGER")
            if "origen" not in cols:
                self._con.execute("ALTER TABLE vaciados ADD COLUMN origen TEXT"
                                  " NOT NULL DEFAULT 'automatico'")
                # Los vaciados viejos con chat_id los confirmó una persona.
                self._con.execute("UPDATE vaciados SET origen='manual'"
                                  " WHERE chat_id IS NOT NULL")
            cols = [f[1] for f in self._con.execute("PRAGMA table_info(rutas)")]
            if "detalle_json" not in cols:
                self._con.execute("ALTER TABLE rutas ADD COLUMN detalle_json TEXT")
            self._con.commit()

    def _ejecutar(self, sql, params=(), commit=False):
        with self._lock:
            filas = self._con.execute(sql, params).fetchall()
            if commit:
                self._con.commit()
            return filas

    def _insertar(self, sql, params) -> int:
        with self._lock:
            nuevo_id = self._con.execute(sql, params).lastrowid
            self._con.commit()
            return nuevo_id

    def sembrar(self):
        """Inserta los basureros de ejemplo que falten. De los que ya existen solo
        actualiza las coordenadas, para que valgan en una base creada antes."""
        with self._lock:
            self._con.executemany(
                "INSERT INTO basureros VALUES (?,?,?,?,?) ON CONFLICT(id)"
                " DO UPDATE SET lat=excluded.lat, lon=excluded.lon",
                [(b.id, b.nombre, b.lat, b.lon, b.altura_cm)
                 for b in BASUREROS_EJEMPLO])
            self._con.commit()

    def listar_basureros(self) -> list[Basurero]:
        return [Basurero(*f) for f in self._ejecutar(
            "SELECT id, nombre, lat, lon, altura_cm FROM basureros ORDER BY id")]

    def obtener_basurero(self, bid: int) -> Basurero | None:
        f = self._ejecutar(
            "SELECT id, nombre, lat, lon, altura_cm FROM basureros WHERE id=?",
            (bid,))
        return Basurero(*f[0]) if f else None

    def existe_lectura(self, bid: int, ts: str) -> bool:
        return bool(self._ejecutar(
            "SELECT 1 FROM lecturas WHERE basurero_id=? AND ts=?", (bid, ts)))

    def guardar_lectura(self, bid, nivel_pct, distancia_cm, bateria_v, ts) -> bool:
        """False si ya había una lectura de ese basurero con ese ts (no se guarda)."""
        with self._lock:
            insertadas = self._con.execute(
                "INSERT INTO lecturas(basurero_id, nivel_pct, distancia_cm,"
                " bateria_v, ts) VALUES (?,?,?,?,?)"
                " ON CONFLICT(basurero_id, ts) DO NOTHING",
                (bid, nivel_pct, distancia_cm, bateria_v, ts)).rowcount
            self._con.commit()
            return insertadas == 1

    def ultimo_nivel(self, bid: int) -> float | None:
        f = self._ejecutar(
            "SELECT nivel_pct FROM lecturas WHERE basurero_id=?"
            " ORDER BY id DESC LIMIT 1", (bid,))
        return f[0][0] if f else None

    def registrar_alerta(self, bid, tipo, nivel_pct, ts):
        self._ejecutar(
            "INSERT INTO alertas(basurero_id, tipo, nivel_pct, ts)"
            " VALUES (?,?,?,?)", (bid, tipo, nivel_pct, ts), commit=True)

    def hay_alerta_desde(self, bid: int, tipo: str, desde_ts: str) -> bool:
        return bool(self._ejecutar(
            "SELECT 1 FROM alertas WHERE basurero_id=? AND tipo=? AND ts>? LIMIT 1",
            (bid, tipo, desde_ts)))

    def registrar_vaciado(self, bid, ts, chat_id=None, origen="automatico") -> int:
        """origen: 'manual' (botón; chat_id = quién confirmó) o 'automatico'
        (detectado por la caída de nivel). Devuelve el id del vaciado."""
        if origen not in ("manual", "automatico"):
            raise ValueError(origen)
        return self._insertar(
            "INSERT INTO vaciados(basurero_id, ts, chat_id, origen)"
            " VALUES (?,?,?,?)", (bid, ts, chat_id, origen))

    # ---- asignaciones ----
    def crear_asignacion(self, bid, ts, asignado_por, chat_id) -> int:
        return self._insertar(
            "INSERT INTO asignaciones(basurero_id, ts_asignado, asignado_por,"
            " chat_id) VALUES (?,?,?,?)", (bid, ts, asignado_por, chat_id))

    def asignacion_pendiente(self, bid: int) -> Asignacion | None:
        f = self._ejecutar(
            f"SELECT {_COLS_ASIGNACION} FROM asignaciones"
            " WHERE basurero_id=? AND estado='pendiente'", (bid,))
        return Asignacion(*f[0]) if f else None

    def asignaciones_pendientes(self) -> list[Asignacion]:
        """De la más antigua a la más reciente."""
        return [Asignacion(*f) for f in self._ejecutar(
            f"SELECT {_COLS_ASIGNACION} FROM asignaciones"
            " WHERE estado='pendiente' ORDER BY id")]

    def cancelar_asignacion(self, asignacion_id: int):
        self._ejecutar("UPDATE asignaciones SET estado='cancelada' WHERE id=?",
                       (asignacion_id,), commit=True)

    def completar_asignacion(self, asignacion_id: int, ts: str, vaciado_id: int):
        self._ejecutar(
            "UPDATE asignaciones SET estado='completada', ts_completado=?,"
            " vaciado_id=? WHERE id=?", (ts, vaciado_id, asignacion_id), commit=True)

    # ---- rutas ----
    def crear_ruta(self, ts, orden: list[int], resumen: str, chat_id,
                   detalle: dict | None = None) -> int:
        return self._insertar(
            "INSERT INTO rutas(ts_propuesta, orden_json, resumen, chat_id,"
            " detalle_json) VALUES (?,?,?,?,?)",
            (ts, json.dumps(orden), resumen, chat_id,
             None if detalle is None else json.dumps(detalle)))

    def obtener_ruta(self, ruta_id: int) -> Ruta | None:
        f = self._ejecutar(f"SELECT {_COLS_RUTA} FROM rutas WHERE id=?", (ruta_id,))
        return Ruta(*f[0]) if f else None

    def ultima_ruta(self) -> Ruta | None:
        f = self._ejecutar(f"SELECT {_COLS_RUTA} FROM rutas ORDER BY id DESC LIMIT 1")
        return Ruta(*f[0]) if f else None

    def ultima_ruta_decidida(self) -> Ruta | None:
        """La última aprobada o rechazada, por momento de la decisión."""
        f = self._ejecutar(
            f"SELECT {_COLS_RUTA} FROM rutas WHERE estado<>'pendiente'"
            " ORDER BY ts_decision DESC, id DESC LIMIT 1")
        return Ruta(*f[0]) if f else None

    def hay_ruta_pendiente(self) -> bool:
        return bool(self._ejecutar(
            "SELECT 1 FROM rutas WHERE estado='pendiente' LIMIT 1"))

    # ---- historial (solo lectura) ----
    def hay_vaciado_desde(self, bid: int, desde_ts: str) -> bool:
        return bool(self._ejecutar(
            "SELECT 1 FROM vaciados WHERE basurero_id=? AND ts>? LIMIT 1",
            (bid, desde_ts)))

    def vaciados_recientes(self, bid: int, limite: int) -> list[tuple[str, str]]:
        """(ts, origen), del más nuevo al más viejo."""
        return self._ejecutar(
            "SELECT ts, origen FROM vaciados WHERE basurero_id=?"
            " ORDER BY id DESC LIMIT ?", (bid, limite))

    def alertas_recientes(self, bid: int, limite: int) -> list[tuple]:
        """(tipo, nivel_pct, ts), de la más nueva a la más vieja."""
        return self._ejecutar(
            "SELECT tipo, nivel_pct, ts FROM alertas WHERE basurero_id=?"
            " ORDER BY id DESC LIMIT ?", (bid, limite))

    def decidir_ruta(self, ruta_id: int, estado: str, quien: str, ts: str) -> bool:
        """False si la ruta no estaba pendiente: solo se decide una vez."""
        with self._lock:
            cambiadas = self._con.execute(
                "UPDATE rutas SET estado=?, decidido_por=?, ts_decision=?"
                " WHERE id=? AND estado='pendiente'",
                (estado, quien, ts, ruta_id)).rowcount
            self._con.commit()
            return cambiadas == 1

    def ultima_bateria(self, bid: int) -> float | None:
        f = self._ejecutar(
            "SELECT bateria_v FROM lecturas WHERE basurero_id=?"
            " ORDER BY id DESC LIMIT 1", (bid,))
        return f[0][0] if f else None

    def lecturas_recientes(self, bid: int, limite: int = 1000) -> list[tuple[float, str]]:
        """(nivel_pct, ts) de las últimas lecturas, de la más nueva a la más vieja."""
        return self._ejecutar(
            "SELECT nivel_pct, ts FROM lecturas WHERE basurero_id=?"
            " ORDER BY id DESC LIMIT ?", (bid, limite))

    def inicio_racha(self, bid: int, nivel_min: float) -> str | None:
        """ts de la primera lectura de la racha actual con nivel >= nivel_min;
        None si la última lectura está por debajo (o no hay lecturas)."""
        f = self._ejecutar(
            "SELECT ts FROM lecturas WHERE basurero_id=? AND id > COALESCE("
            "(SELECT MAX(id) FROM lecturas WHERE basurero_id=? AND nivel_pct<?), 0)"
            " ORDER BY id LIMIT 1", (bid, bid, nivel_min))
        return f[0][0] if f else None

    def ultimo_vaciado_ts(self, bid: int) -> str | None:
        f = self._ejecutar(
            "SELECT ts FROM vaciados WHERE basurero_id=? ORDER BY id DESC LIMIT 1",
            (bid,))
        return f[0][0] if f else None

    def ultimas_lecturas(self) -> list[tuple[Basurero, float | None, str | None]]:
        """(basurero, último nivel, ts) de cada basurero; None si nunca reportó."""
        filas = self._ejecutar(
            "SELECT b.id, b.nombre, b.lat, b.lon, b.altura_cm, l.nivel_pct, l.ts"
            " FROM basureros b LEFT JOIN lecturas l"
            " ON l.id = (SELECT MAX(id) FROM lecturas WHERE basurero_id=b.id)"
            " ORDER BY b.id")
        return [(Basurero(*f[:5]), f[5], f[6]) for f in filas]

    def contar(self, tabla: str) -> int:
        if tabla not in ("basureros", "lecturas", "alertas", "vaciados",
                         "asignaciones", "rutas"):
            raise ValueError(tabla)
        return self._ejecutar(f"SELECT COUNT(*) FROM {tabla}")[0][0]
