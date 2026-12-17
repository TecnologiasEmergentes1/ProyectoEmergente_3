"""Propuesta de rutas de recolección (comando /ruta).

El código decide qué basureros entran y en qué orden, de forma determinista y según
la ubicación (ver backend/ruta.py). Un modelo de lenguaje con API compatible con
OpenAI solo redacta el resumen; si no se puede usar (sin key, red, 429, respuesta
inválida...), el resumen lo arma el código. No se envía ni se guarda nada."""
import json
import logging
import math
import os
import re

import requests

from backend import estados, ruta

log = logging.getLogger("agente")

TIMEOUT_POR_DEFECTO_S = 10.0
MAX_ANTIGUEDAD_MIN = 30  # igual que el plazo de la alerta "sin comunicación"
MAX_LINEAS_RESUMEN = 4
MAX_CARACTERES_RESUMEN = 500
NIVEL_URGENTE = 80  # un amarillo desde este nivel es urgente
HORAS_URGENTE = 12  # también si se llena en menos de este tiempo
DESVIO_MAX_POR_DEFECTO_KM = 0.3
SIN_IA = "(orden calculado sin IA)"
ROJO, URGENTE, DE_PASO = "rojo", "amarillo urgente", "amarillo de paso"

PROMPT_SISTEMA = """\
Sos un asistente que explica al supervisor una ruta de recolección de basureros que
ya está calculada. No podés cambiar el orden, ni agregar o quitar paradas. Solo
recomendás: no podés despachar camiones, asignar recolecciones ni modificar ningún
dato.

Recibís un JSON con las paradas en orden de visita, la distancia total y los
amarillos que quedaron fuera. Cada parada tiene: id, tipo, nivel_pct,
velocidad_pct_h (puntos de llenado por hora), horas_hasta_lleno, lat, lon,
antiguedad_min (minutos desde la última lectura) y sin_comunicacion. Un null
significa que no se conoce.

Respondé únicamente con un objeto JSON de esta forma:
{"resumen": "texto"}
"resumen" va en español, en 4 líneas como máximo: explicá el orden y avisá de
situaciones raras (sensor sin comunicación, llenado muy rápido). Nombrá los
basureros como #id y no menciones ids que no estén en los datos."""


class _SinIA(Exception):
    """No se pudo usar el modelo; el mensaje es el motivo que va al log."""


def proponer_ruta(basureros: list[dict]) -> dict:
    """Propone qué basureros visitar y en qué orden.

    Entrada: una lista con TODOS los basureros (también los verdes y los que ya
    tienen recolección pendiente), cada uno así:

        {
            "id": 2,                    # int
            "nombre": "Parque Central", # str
            "lat": 14.1018,             # float, o None
            "lon": -87.2065,            # float, o None
            "nivel_pct": 92.5,          # float 0-100, o None si nunca reportó
            "bateria_v": 3.9,           # float, o None si nunca reportó
            "minutos_en_rojo": 35,      # int; 0 si no está en rojo
            "pendiente": False,         # bool: ya tiene una asignación pendiente
            "antiguedad_min": 4,        # int: edad de la última lectura, o None
            "velocidad_pct_h": 12.5,    # float: ritmo de llenado, o None
        }

    El nivel y la batería son los de la última lectura válida, aunque sea vieja.

    Salida:

        {
            "orden": [2, 3],            # ids en orden de visita
            "resumen": "texto",         # explicación breve para el supervisor
            "tipos": {2: "rojo", 3: "amarillo urgente"},
            "distancia_km": 3.4,        # entrada, paradas, salida; None sin entrada
            "fuera": [{"id": 5, "motivo": "..."}],  # amarillos que no entraron
            "entrada": (14.11, -87.19), # o None
            "salida": (14.08, -87.19),  # o None
        }

    Reglas que debe respetar cualquier reemplazo (el bot rechaza la propuesta si
    no cumple las dos primeras; las claves después de "resumen" son opcionales):
      * "orden" es una lista de ids (int) presentes en la entrada, sin repetir.
      * "resumen" es un str. El bot muestra como mucho 1000 caracteres.
      * Si no hay nada que recoger, "orden" es [].
      * No debe enviar ni guardar nada: solo propone; decide el supervisor.
      * Se ejecuta en el hilo del bot: mientras no retorne, el bot no atiende
        botones ni comandos.

    Selección (nunca verdes ni basureros con asignación pendiente): los rojos y
    los amarillos urgentes entran siempre; los demás amarillos, de menor a mayor
    desvío, mientras no supere RUTA_DESVIO_MAX_KM. El orden es el recorrido más
    corto de RUTA_ENTRADA a RUTA_SALIDA. Los basureros con lectura vieja o sin
    coordenadas no se pueden ubicar con confianza y van al final. Sin entrada
    configurada entran todos los amarillos y rojos, de mayor a menor nivel.

    Nunca lanza por un fallo del modelo: el resumen termina en SIN_IA.
    """
    candidatos = _orden_simple(basureros)
    entrada = _punto_env("ENTRADA")
    salida = _punto_env("SALIDA") or entrada

    # Con lectura vieja van al final, de mayor a menor nivel, sin filtro de desvío.
    viejos = [b for b in candidatos if not _es_reciente(b)]
    recientes = [b for b in candidatos if _es_reciente(b)]
    fuera, sin_coordenadas = [], []
    if entrada is None:
        paradas = recientes + viejos
    else:
        paradas, fuera, sin_coordenadas = _planificar(recientes, entrada, salida)
        paradas += viejos

    tipos = {b["id"]: _tipo(b) for b in paradas}
    km = None
    if entrada is not None and paradas:
        puntos = [p for p in map(_punto, paradas) if p]
        km = round(ruta.longitud_km([entrada, *puntos, salida]), 2)
    resultado = {"orden": [b["id"] for b in paradas], "tipos": tipos,
                 "distancia_km": km, "fuera": fuera, "entrada": entrada,
                 "salida": salida}

    notas = []
    if entrada is None and paradas:
        notas.append("Sin entrada configurada (RUTA_ENTRADA_LAT/LON): orden por "
                     "nivel, sin ubicación.")
    if sin_coordenadas:
        notas.append(f"Al final, sin coordenadas: {_lista_ids(sin_coordenadas)}.")
    if viejos:
        notas.append(f"Al final, con lectura vieja: {_lista_ids(viejos)}.")

    if not paradas:
        resumen = ("Sin paradas: los amarillos quedan fuera de la ruta." if fuera
                   else "No hay basureros que necesiten recolección")
        return {**resultado, "resumen": resumen}

    try:
        resumen = _consultar_modelo(paradas, tipos, km, fuera)
    except _SinIA as e:
        log.warning("Ruta sin IA: %s", e)
        resumen = None
    except Exception as e:  # el bot nunca se queda sin respuesta
        # Solo el tipo: el texto de la excepción podría incluir la key.
        log.error("Ruta sin IA: error inesperado (%s)", type(e).__name__)
        resumen = None
    if resumen is None:
        resumen = " ".join([_resumen_simple(paradas, entrada), *notas, SIN_IA])
    else:
        resumen = " ".join([resumen, *notas])
    return {**resultado, "resumen": resumen}


def _planificar(recientes: list[dict], entrada, salida):
    """(paradas en orden, amarillos fuera, obligatorios sin coordenadas)."""
    desvio_max = _desvio_max()
    ubicables = sorted((b for b in recientes if _punto(b)), key=lambda b: b["id"])
    sin_coordenadas = [b for b in recientes
                       if not _punto(b) and _tipo(b) != DE_PASO]
    fuera = [{"id": b["id"], "motivo": "sin coordenadas"} for b in recientes
             if not _punto(b) and _tipo(b) == DE_PASO]

    def ordenar(bs):
        return [bs[i] for i in ruta.ordenar(entrada, salida, [_punto(b) for b in bs])]

    paradas = ordenar([b for b in ubicables if _tipo(b) != DE_PASO])
    opcionales = [b for b in ubicables if _tipo(b) == DE_PASO]
    while opcionales:
        recorrido = [entrada, *map(_punto, paradas), salida]
        desvios = {b["id"]: ruta.desvio_km(recorrido, _punto(b)) for b in opcionales}
        elegido = min(opcionales, key=lambda b: (desvios[b["id"]], b["id"]))
        if desvios[elegido["id"]] > desvio_max:
            fuera += [{"id": b["id"],
                       "motivo": f"desvío de {desvios[b['id']]:.2f} km "
                                 f"(máximo {desvio_max:.2f})"} for b in opcionales]
            break
        opcionales.remove(elegido)
        paradas = ordenar(paradas + [elegido])
    return paradas + sin_coordenadas, fuera, sin_coordenadas


def calcular_prioridad(basurero: dict) -> tuple:
    """Calcula una prioridad numérica (mayor = atender primero).

    Criterios (en orden de importancia):
    1) nivel_pct más alto
    2) más minutos en rojo
    3) batería más baja (puede dejar de reportar)

    Devuelve una tupla para poder comparar/ordenar directamente.
    """
    nivel = basurero.get("nivel_pct") or 0
    minutos_en_rojo = basurero.get("minutos_en_rojo") or 0
    bateria_v = basurero.get("bateria_v")

    # Bono pequeño por batería baja: 3.6V se toma como referencia saludable.
    bono_bateria = 0.0 if bateria_v is None else max(0.0, 3.6 - float(bateria_v)) * 10
    return (nivel, minutos_en_rojo, bono_bateria)


def _orden_simple(basureros: list[dict]) -> list[dict]:
    """Selecciona candidatos (amarillo/rojo, sin pendiente, con lectura) y los ordena.

    Orden: mayor prioridad primero; a empate completo, id ascendente para estabilidad.
    """
    candidatos = []
    for basurero in basureros:
        sin_pendiente = not basurero["pendiente"]
        tiene_nivel = basurero["nivel_pct"] is not None
        if not sin_pendiente or not tiene_nivel:
            continue
        if estados.estado_de(basurero["nivel_pct"]) == estados.VERDE:
            continue
        candidatos.append(basurero)

    candidatos.sort(
        key=lambda b: (
            -calcular_prioridad(b)[0],
            -calcular_prioridad(b)[1],
            -calcular_prioridad(b)[2],
            b["id"],
        )
    )
    return candidatos


def _horas_hasta_lleno(b: dict) -> float | None:
    velocidad = b.get("velocidad_pct_h")
    if velocidad is None or velocidad <= 0:
        return None
    return (100 - b["nivel_pct"]) / velocidad


def _tipo(b: dict) -> str:
    """Tipo de parada de un basurero amarillo o rojo."""
    if estados.estado_de(b["nivel_pct"]) == estados.ROJO:
        return ROJO
    horas = _horas_hasta_lleno(b)
    if b["nivel_pct"] >= NIVEL_URGENTE or (horas is not None and horas < HORAS_URGENTE):
        return URGENTE
    return DE_PASO


def _resumen_simple(paradas: list[dict], entrada) -> str:
    rojos = sum(estados.estado_de(b["nivel_pct"]) == estados.ROJO for b in paradas)
    criterio = ("Ordenadas de mayor a menor nivel." if entrada is None
                else "Recorrido más corto desde la entrada hasta la salida.")
    return (f"Paradas: {len(paradas)} (en rojo: {rojos}, en amarillo: "
            f"{len(paradas) - rojos}). {criterio}")


def _lista_ids(basureros: list[dict]) -> str:
    return ", ".join(f"#{b['id']}" for b in basureros)


def _es_reciente(b: dict) -> bool:
    edad = b.get("antiguedad_min")
    return edad is not None and edad <= MAX_ANTIGUEDAD_MIN


# ---- configuración y coordenadas ----
def _coordenadas(lat, lon) -> tuple[float, float] | None:
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):  # también descarta nan
        return None
    return lat, lon


def _punto(b: dict) -> tuple[float, float] | None:
    return _coordenadas(b.get("lat"), b.get("lon"))


def _punto_env(nombre: str) -> tuple[float, float] | None:
    crudos = [os.getenv(f"RUTA_{nombre}_{eje}", "").strip() for eje in ("LAT", "LON")]
    punto = _coordenadas(*crudos)
    if punto is None and any(crudos):
        log.warning("RUTA_%s_LAT/LON inválidas; se ignoran", nombre)
    return punto


def _numero_env(nombre: str, por_defecto: float, minimo_incluido: bool) -> float:
    crudo = os.getenv(nombre, "").strip()
    if not crudo:
        return por_defecto
    try:
        valor = float(crudo)
    except ValueError:
        valor = -1
    if math.isfinite(valor) and (valor > 0 or (minimo_incluido and valor == 0)):
        return valor
    log.warning("%s inválido; se usa %s", nombre, por_defecto)
    return por_defecto


def _desvio_max() -> float:
    return _numero_env("RUTA_DESVIO_MAX_KM", DESVIO_MAX_POR_DEFECTO_KM, True)


# ---- modelo ----
def _configuracion_llm() -> tuple[str, str, str]:
    """Lee y valida la configuración mínima del modelo desde entorno."""
    clave = os.getenv("LLM_API_KEY", "").strip()
    url = os.getenv("LLM_BASE_URL", "").strip().rstrip("/")
    modelo = os.getenv("LLM_MODEL", "").strip()
    if not clave:
        raise _SinIA("falta LLM_API_KEY")
    if not url or not modelo:
        raise _SinIA("falta LLM_BASE_URL o LLM_MODEL")
    return clave, url, modelo


def _armar_datos_para_modelo(paradas: list[dict], tipos: dict, km, fuera) -> dict:
    """Prepara el JSON que se envía al modelo (solo datos necesarios)."""
    datos = {"paradas": [], "distancia_total_km": km, "amarillos_fuera": fuera}
    for basurero in paradas:
        horas = _horas_hasta_lleno(basurero)
        datos["paradas"].append({
            "id": basurero["id"],
            "tipo": tipos[basurero["id"]],
            "nivel_pct": basurero["nivel_pct"],
            "velocidad_pct_h": basurero.get("velocidad_pct_h"),
            "horas_hasta_lleno": None if horas is None else round(horas, 1),
            "lat": basurero.get("lat"),
            "lon": basurero.get("lon"),
            "antiguedad_min": basurero.get("antiguedad_min"),
            "sin_comunicacion": not _es_reciente(basurero),
        })
    return datos


def _consultar_modelo(paradas: list[dict], tipos: dict, km, fuera) -> str:
    """Pide al modelo un resumen validado de la ruta ya calculada."""
    clave, url, modelo = _configuracion_llm()
    datos = _armar_datos_para_modelo(paradas, tipos, km, fuera)

    try:
        respuesta = requests.post(
            f"{url}/chat/completions",
            headers={"Authorization": f"Bearer {clave}"},
            json={
                "model": modelo,
                "temperature": 0,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": PROMPT_SISTEMA},
                    {"role": "user", "content": json.dumps(datos)},
                ],
            },
            timeout=_numero_env("LLM_TIMEOUT", TIMEOUT_POR_DEFECTO_S, False),
        )
    except requests.Timeout:
        raise _SinIA("timeout") from None
    except requests.RequestException as exc:
        raise _SinIA(f"error de red ({type(exc).__name__})") from None

    if respuesta.status_code == 429:
        raise _SinIA("límite de uso del proveedor (HTTP 429)")
    if respuesta.status_code != 200:
        raise _SinIA(f"HTTP {respuesta.status_code}")

    orden = [basurero["id"] for basurero in paradas]
    ids_conocidos = set(orden) | {item["id"] for item in fuera}
    return _validar(respuesta, orden, ids_conocidos)


def _validar(r, orden: list[int], conocidos: set[int]) -> str:
    try:
        contenido = json.loads(r.json()["choices"][0]["message"]["content"])
        resumen = contenido["resumen"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise _SinIA("respuesta inválida: no es el JSON pedido") from None
    if "orden" in contenido and contenido["orden"] != orden:
        raise _SinIA("respuesta inválida: intentó cambiar el orden")
    if not isinstance(resumen, str) or not resumen.strip():
        raise _SinIA("respuesta inválida: falta el resumen")
    if not {int(i) for i in re.findall(r"#(\d+)", resumen)} <= conocidos:
        raise _SinIA("respuesta inválida: menciona ids que no existen")
    lineas = [linea.strip() for linea in resumen.splitlines() if linea.strip()]
    return "\n".join(lineas[:MAX_LINEAS_RESUMEN])[:MAX_CARACTERES_RESUMEN]
