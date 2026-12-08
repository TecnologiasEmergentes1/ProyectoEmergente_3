"""Propuesta de rutas de recolección (comando /ruta).

Por ahora son reglas fijas, sin IA. Para cambiarla por una versión con LLM basta
reemplazar `proponer_ruta` respetando el formato de su docstring."""
from backend import estados


def proponer_ruta(basureros: list[dict]) -> dict:
    """Propone qué basureros visitar y en qué orden.

    Entrada: una lista con TODOS los basureros (también los verdes y los que ya
    tienen recolección pendiente), cada uno así:

        {
            "id": 2,                    # int
            "nombre": "Parque Central", # str
            "lat": 14.1018,             # float
            "lon": -87.2065,            # float
            "nivel_pct": 92.5,          # float 0-100, o None si nunca reportó
            "bateria_v": 3.9,           # float, o None si nunca reportó
            "minutos_en_rojo": 35,      # int; 0 si no está en rojo
            "pendiente": False,         # bool: ya tiene una asignación pendiente
        }

    El nivel y la batería son los de la última lectura válida, aunque sea vieja.

    Salida:

        {
            "orden": [2, 3],            # ids en orden de visita
            "resumen": "texto",         # explicación breve para el supervisor
        }

    Reglas que debe respetar cualquier reemplazo (el bot rechaza la propuesta si
    no cumple las dos primeras):
      * "orden" es una lista de ids (int) presentes en la entrada, sin repetir.
      * "resumen" es un str. El bot muestra como mucho 1000 caracteres.
      * Si no hay nada que recoger, "orden" es [].
      * No debe enviar ni guardar nada: solo propone; decide el supervisor.
      * Se ejecuta en el hilo del bot: mientras no retorne, el bot no atiende
        botones ni comandos. Si llama a un servicio externo, que tenga un
        timeout corto y lance una excepción al vencer (el bot la maneja).

    Esta versión incluye los basureros en amarillo o rojo sin asignación
    pendiente, ordenados por nivel descendente; a igual nivel, primero el que
    lleva más minutos en rojo.
    """
    elegidos = [
        b for b in basureros
        if not b["pendiente"] and b["nivel_pct"] is not None
        and estados.estado_de(b["nivel_pct"]) != estados.VERDE]
    elegidos.sort(key=lambda b: (-b["nivel_pct"], -b["minutos_en_rojo"], b["id"]))
    if not elegidos:
        return {"orden": [], "resumen": "No hay basureros que necesiten recolección"}
    rojos = sum(estados.estado_de(b["nivel_pct"]) == estados.ROJO for b in elegidos)
    resumen = (f"Paradas: {len(elegidos)} (en rojo: {rojos}, en amarillo: "
               f"{len(elegidos) - rojos}). Ordenadas de mayor a menor nivel.")
    return {"orden": [b["id"] for b in elegidos], "resumen": resumen}
