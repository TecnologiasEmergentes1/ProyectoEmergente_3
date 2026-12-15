"""El modelo 3D de web/ar/modelo/ existe y es válido para model-viewer y Quick Look.

Se regenera con Blender (ver web/ar/README.md; fuente en modelo3d/); estas pruebas no necesitan Blender.
"""
import json
import struct
import zipfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
MODELO = RAIZ / "web" / "ar" / "modelo"
FUENTE = RAIZ / "modelo3d"  # fuera de web/ para que GitHub Pages no lo publique
MAX_BYTES = 5 * 1024 * 1024  # que cargue rápido con datos móviles


def _json_glb() -> dict:
    datos = (MODELO / "basurero.glb").read_bytes()
    magia, version, largo = struct.unpack_from("<4sII", datos, 0)
    assert magia == b"glTF" and version == 2, "no es un GLB de glTF 2.0"
    assert largo == len(datos), "largo del GLB no coincide con el archivo"
    largo_json, tipo = struct.unpack_from("<I4s", datos, 12)
    assert tipo == b"JSON"
    return json.loads(datos[20:20 + largo_json])


def test_archivos_generados():
    for carpeta, nombres in ((FUENTE, ("basurero.py", "basurero.blend")),
                             (MODELO, ("basurero.glb", "basurero.usdz", "poster.webp"))):
        for nombre in nombres:
            ruta = carpeta / nombre
            assert ruta.is_file(), f"falta {ruta}"
            assert 0 < ruta.stat().st_size <= MAX_BYTES, f"{nombre} vacío o muy pesado"


def test_web_solo_publica_lo_necesario():
    """El .blend y el script generador no deben ir dentro de web/ (Pages los publicaría)."""
    assert sorted(p.name for p in MODELO.iterdir()) == [
        "basurero.glb", "basurero.usdz", "poster.webp"]


def test_glb_valido_y_sin_camaras_ni_luces():
    gltf = _json_glb()
    assert len(gltf["meshes"]) >= 10
    assert len(gltf["materials"]) >= 5
    assert "cameras" not in gltf
    assert "KHR_lights_punctual" not in gltf.get("extensionsUsed", [])


def test_glb_a_escala_real():
    """Cuerpo de 1 m (basurero 1 en db.py): con tapa y panel, entre 1,2 y 2 m de alto."""
    gltf = _json_glb()
    # El exportador deja la malla del cuerpo con sus vértices en su lugar y las
    # posiciones de cada nodo en "translation"; alcanza con el alto en Y del cuerpo.
    cuerpo = next(n for n in gltf["nodes"] if n["name"] == "Cuerpo")
    acc = gltf["accessors"][gltf["meshes"][cuerpo["mesh"]]["primitives"][0]["attributes"]["POSITION"]]
    alto_cuerpo = acc["max"][1] - acc["min"][1]
    assert abs(alto_cuerpo - 1.0) < 0.01
    # Solo nodos raíz: los hijos (celdas del panel) tienen posición relativa al padre.
    hijos = {h for n in gltf["nodes"] for h in n.get("children", [])}
    alto_total = max(
        gltf["accessors"][p["attributes"]["POSITION"]]["max"][1]
        + n.get("translation", [0, 0, 0])[1]
        for i, n in enumerate(gltf["nodes"]) if "mesh" in n and i not in hijos
        for p in gltf["meshes"][n["mesh"]]["primitives"])
    assert 1.2 < alto_total < 2.0


def test_usdz_valido():
    with zipfile.ZipFile(MODELO / "basurero.usdz") as z:
        nombres = z.namelist()
        assert nombres[0].endswith((".usdc", ".usda")), "el primer archivo debe ser la escena"
        # Quick Look exige que el USDZ no esté comprimido.
        assert all(i.compress_type == zipfile.ZIP_STORED for i in z.infolist())
