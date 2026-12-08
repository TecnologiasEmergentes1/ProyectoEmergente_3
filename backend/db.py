"""Acceso a SQLite. Una sola conexión compartida protegida por un lock
(el callback MQTT y el hilo de revisión la usan a la vez)."""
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


# Coordenadas aproximadas de puntos reales de Tegucigalpa.
BASUREROS_EJEMPLO = [
    Basurero(1, "Parque Central (Catedral)", 14.10180, -87.20650, 100.0),
    Basurero(2, "UNAH Ciudad Universitaria", 14.08470, -87.16480, 120.0),
    Basurero(3, "Parque La Leona", 14.10120, -87.19450, 80.0),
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
        """Inserta los basureros de ejemplo si la tabla está vacía."""
        if self._ejecutar("SELECT COUNT(*) FROM basureros")[0][0]:
            return
        with self._lock:
            self._con.executemany(
                "INSERT INTO basureros VALUES (?,?,?,?,?)",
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

    def guardar_lectura(self, bid, nivel_pct, distancia_cm, bateria_v, ts):
        self._ejecutar(
            "INSERT INTO lecturas(basurero_id, nivel_pct, distancia_cm,"
            " bateria_v, ts) VALUES (?,?,?,?,?)",
            (bid, nivel_pct, distancia_cm, bateria_v, ts), commit=True)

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

    def completar_asignacion(self, asignacion_id: int, ts: str, vaciado_id: int):
        self._ejecutar(
            "UPDATE asignaciones SET estado='completada', ts_completado=?,"
            " vaciado_id=? WHERE id=?", (ts, vaciado_id, asignacion_id), commit=True)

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
                         "asignaciones"):
            raise ValueError(tabla)
        return self._ejecutar(f"SELECT COUNT(*) FROM {tabla}")[0][0]
