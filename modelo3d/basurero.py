"""Modelo 3D del basurero de Ciudad Limpia (contenedor + caja del sensor + panel solar).

Genera:
  modelo3d/basurero.blend      -> para abrirlo y retocarlo en Blender (fuera de web/)
  web/ar/modelo/basurero.glb   -> model-viewer (web y Android)
  web/ar/modelo/basurero.usdz  -> Quick Look (iPhone)
  web/ar/modelo/poster.webp    -> imagen que muestra la página mientras carga el modelo

Uso (desde la raíz del repo; Blender 4.2 o superior):
  blender -b --factory-startup -P modelo3d/basurero.py

Unidades en metros y escala real: en RA el basurero se ve de su tamaño en la calle.
El origen está en el piso, al centro de la base. Blender usa Z hacia arriba; el
exportador de glTF lo convierte a Y hacia arriba.
"""
import math
from pathlib import Path

import bpy

CARPETA = Path(__file__).resolve().parent  # modelo3d/: guarda el .blend
SALIDA_WEB = CARPETA.parent / "web" / "ar" / "modelo"  # lo que publica la página

# ---- Medidas (m). El cuerpo mide 1,00 m: la altura del basurero 1 en backend/db.py.
ANCHO = 0.60
ALTO_CUERPO = 1.00
ALTO_BASE = 0.05
ALTO_TAPA = 0.06
VOLADIZO_TAPA = 0.025

# ---- Colores (los de web/css/styles.css)
COLORES = {
    "cuerpo": ("#0f766e", 0.45, 0.0),    # --primary
    "tapa": ("#115e59", 0.40, 0.0),      # --primary-dark
    "base": ("#1e293b", 0.60, 0.0),
    "franja": ("#ffffff", 0.50, 0.0),
    "texto": ("#0f172a", 0.50, 0.0),     # --text
    "caja": ("#e2e8f0", 0.35, 0.0),      # caja del sensor
    "sensor": ("#c0c7d0", 0.25, 0.9),    # «ojos» del HC-SR04
    "sensor_fondo": ("#1d4ed8", 0.40, 0.0),
    "led_verde": ("#22c55e", 0.30, 0.0),
    "led_amarillo": ("#eab308", 0.30, 0.0),
    "led_rojo": ("#ef4444", 0.30, 0.0),
    "led_azul": ("#3b82f6", 0.30, 0.0),
    "metal": ("#94a3b8", 0.30, 0.9),
    "celdas": ("#1e3a8a", 0.15, 0.3),
}
EMISIVOS = {"led_verde", "led_amarillo", "led_rojo", "led_azul"}


def hex_lineal(h: str) -> tuple:
    """#rrggbb (sRGB) a RGBA lineal, que es lo que espera Principled BSDF."""
    def canal(c):
        c /= 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    h = h.lstrip("#")
    return tuple(canal(int(h[i:i + 2], 16)) for i in (0, 2, 4)) + (1.0,)


def crear_materiales() -> dict:
    mats = {}
    for nombre, (color, rugosidad, metal) in COLORES.items():
        m = bpy.data.materials.new(nombre)
        m.use_nodes = True
        bsdf = m.node_tree.nodes["Principled BSDF"]
        rgba = hex_lineal(color)
        bsdf.inputs["Base Color"].default_value = rgba
        bsdf.inputs["Roughness"].default_value = rugosidad
        bsdf.inputs["Metallic"].default_value = metal
        if nombre in EMISIVOS:
            bsdf.inputs["Emission Color"].default_value = rgba
            bsdf.inputs["Emission Strength"].default_value = 2.0
        m.diffuse_color = rgba  # color en la vista sólida
        mats[nombre] = m
    return mats


def caja(nombre, tam, pos, mat, bisel=0.0, rot=(0, 0, 0), padre=None):
    """Prisma de tamaño tam=(x, y, z) centrado en pos, con bisel opcional."""
    bpy.ops.mesh.primitive_cube_add(size=1, location=pos, rotation=rot)
    o = bpy.context.active_object
    o.name = nombre
    o.scale = tam
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    if bisel:
        b = o.modifiers.new("Bisel", "BEVEL")
        b.width = bisel
        b.segments = 3
        b.limit_method = "ANGLE"
    o.data.materials.append(mat)
    if padre:
        o.parent = padre
    return o


def cilindro(nombre, radio, largo, pos, mat, rot=(0, 0, 0), vertices=32):
    bpy.ops.mesh.primitive_cylinder_add(radius=radio, depth=largo, location=pos,
                                        rotation=rot, vertices=vertices)
    o = bpy.context.active_object
    o.name = nombre
    o.data.materials.append(mat)
    bpy.ops.object.shade_smooth()
    return o


def texto(nombre, contenido, pos, tam, mat):
    """Texto en relieve sobre la cara frontal (-Y), convertido a malla."""
    bpy.ops.object.text_add(location=pos, rotation=(math.radians(90), 0, 0))
    o = bpy.context.active_object
    o.name = nombre
    o.data.body = contenido
    o.data.size = tam
    o.data.extrude = 0.002
    o.data.align_x = "CENTER"
    o.data.align_y = "CENTER"
    o.data.materials.append(mat)
    bpy.ops.object.convert(target="MESH")
    return o


def construir(mats):
    frente = -ANCHO / 2  # cara frontal en -Y (la que mira a la cámara)

    # Contenedor
    caja("Base", (ANCHO + 0.04, ANCHO + 0.04, ALTO_BASE),
         (0, 0, ALTO_BASE / 2), mats["base"], bisel=0.008)
    z_cuerpo = ALTO_BASE + ALTO_CUERPO / 2
    caja("Cuerpo", (ANCHO, ANCHO, ALTO_CUERPO), (0, 0, z_cuerpo),
         mats["cuerpo"], bisel=0.03)
    # Franja blanca con el nombre
    z_franja = ALTO_BASE + ALTO_CUERPO * 0.62
    caja("Franja", (ANCHO * 0.86, 0.006, 0.14), (0, frente - 0.002, z_franja),
         mats["franja"], bisel=0.002)
    texto("Texto", "CIUDAD LIMPIA", (0, frente - 0.006, z_franja), 0.065, mats["texto"])

    # Tapa con manija
    z_tapa = ALTO_BASE + ALTO_CUERPO + ALTO_TAPA / 2
    tapa_lado = ANCHO + 2 * VOLADIZO_TAPA
    caja("Tapa", (tapa_lado, tapa_lado, ALTO_TAPA), (0, 0, z_tapa),
         mats["tapa"], bisel=0.015)
    caja("Manija", (0.22, 0.03, 0.025),
         (0, -tapa_lado / 2 - 0.012, z_tapa - 0.01), mats["tapa"], bisel=0.008)
    techo = z_tapa + ALTO_TAPA / 2

    # Caja del sensor (ESP32 + HC-SR04) al frente de la tapa
    caja_tam = (0.20, 0.12, 0.08)
    caja_y = frente + 0.12
    caja_z = techo + caja_tam[2] / 2
    caja("CajaSensor", caja_tam, (0, caja_y, caja_z), mats["caja"], bisel=0.01)
    frente_caja = caja_y - caja_tam[1] / 2
    # Placa azul del HC-SR04 con sus dos transductores
    caja("PlacaHCSR04", (0.135, 0.004, 0.05), (0, frente_caja - 0.002, caja_z + 0.005),
         mats["sensor_fondo"])
    for i, x in enumerate((-0.035, 0.035)):
        cilindro(f"Transductor{i + 1}", 0.019, 0.02,
                 (x, frente_caja - 0.012, caja_z + 0.005), mats["sensor"],
                 rot=(math.radians(90), 0, 0))
    # LEDs de estado: verde, amarillo, rojo y azul (recolección pendiente)
    for i, color in enumerate(("led_verde", "led_amarillo", "led_rojo", "led_azul")):
        x = -0.045 + i * 0.03
        cilindro(f"LED_{color[4:]}", 0.006, 0.01,
                 (x, frente_caja - 0.004, caja_z - 0.028), mats[color],
                 rot=(math.radians(90), 0, 0), vertices=16)

    # Panel solar sobre un poste en la parte trasera de la tapa
    poste_alto = 0.32
    poste_y = ANCHO / 2 - 0.08
    cilindro("Poste", 0.018, poste_alto, (0, poste_y, techo + poste_alto / 2),
             mats["metal"], vertices=24)
    inclinacion = math.radians(30)  # mirando al frente y hacia arriba
    panel_centro = (0, poste_y - 0.02, techo + poste_alto + 0.02)
    rot = (inclinacion, 0, 0)  # giro en X positivo: la cara de las celdas va hacia -Y
    panel = caja("PanelSolar", (0.46, 0.32, 0.018), panel_centro, mats["metal"],
                 bisel=0.004, rot=rot)
    # Celdas: una placa azul y una grilla de líneas, hijas del panel (siguen su giro)
    celdas = caja("Celdas", (0.43, 0.29, 0.004), (0, 0, 0.0095), mats["celdas"])
    celdas.parent = panel
    for i in range(1, 4):  # 3 líneas verticales -> 4 columnas
        x = -0.215 + i * 0.43 / 4
        caja(f"LineaV{i}", (0.003, 0.29, 0.002), (x, 0, 0.0125), mats["metal"], padre=panel)
    for i in range(1, 3):  # 2 líneas horizontales -> 3 filas
        y = -0.145 + i * 0.29 / 3
        caja(f"LineaH{i}", (0.43, 0.003, 0.002), (0, y, 0.0125), mats["metal"], padre=panel)
    soporte = caja("Soporte", (0.06, 0.06, 0.03),
                   (0, poste_y - 0.01, techo + poste_alto), mats["metal"], bisel=0.004)
    return soporte


def escena_poster():
    """Cámara y luces solo para el póster (no se exportan)."""
    bpy.ops.object.camera_add(location=(1.55, -2.35, 1.45))
    cam = bpy.context.active_object
    cam.name = "CamaraPoster"
    cam.data.lens = 50
    restr = cam.constraints.new("TRACK_TO")
    bpy.ops.object.empty_add(location=(0, 0, 0.68))
    objetivo = bpy.context.active_object
    objetivo.name = "ObjetivoPoster"
    restr.target = objetivo
    bpy.context.scene.camera = cam

    bpy.ops.object.light_add(type="SUN", location=(2, -2, 4))
    sol = bpy.context.active_object
    sol.name = "SolPoster"
    sol.data.energy = 3.5
    sol.rotation_euler = (math.radians(50), math.radians(10), math.radians(35))

    mundo = bpy.data.worlds.new("Mundo") if not bpy.context.scene.world else bpy.context.scene.world
    bpy.context.scene.world = mundo
    mundo.use_nodes = True
    fondo = mundo.node_tree.nodes["Background"]
    fondo.inputs["Color"].default_value = (0.9, 0.93, 0.95, 1)
    fondo.inputs["Strength"].default_value = 0.9
    return [cam, objetivo, sol]


def main():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    escena = bpy.context.scene
    escena.unit_settings.system = "METRIC"
    escena.unit_settings.scale_length = 1.0

    SALIDA_WEB.mkdir(parents=True, exist_ok=True)
    mats = crear_materiales()
    construir(mats)
    extras = escena_poster()

    bpy.ops.wm.save_as_mainfile(filepath=str(CARPETA / "basurero.blend"))

    # Exportar solo el basurero (sin cámara, luces ni objetivo)
    bpy.ops.object.select_all(action="SELECT")
    for o in extras:
        o.select_set(False)
    bpy.ops.export_scene.gltf(
        filepath=str(SALIDA_WEB / "basurero.glb"), export_format="GLB",
        use_selection=True, export_apply=True, export_yup=True,
        export_cameras=False, export_lights=False)
    bpy.ops.wm.usd_export(
        filepath=str(SALIDA_WEB / "basurero.usdz"), selected_objects_only=True,
        export_materials=True, export_animation=False,
        export_lights=False, export_cameras=False,
        convert_world_material=False,  # si no, el fondo del póster va como textura .exr
        # Quick Look espera Y hacia arriba, como glTF
        convert_orientation=True, export_global_up_selection="Y",
        export_global_forward_selection="NEGATIVE_Z")

    # Póster
    escena.render.engine = "BLENDER_EEVEE"
    escena.render.resolution_x = escena.render.resolution_y = 800
    escena.render.film_transparent = True
    escena.render.image_settings.file_format = "WEBP"
    escena.render.image_settings.color_mode = "RGBA"
    escena.render.image_settings.quality = 85
    escena.render.filepath = str(SALIDA_WEB / "poster.webp")
    bpy.ops.render.render(write_still=True)
    print("Listo:", ", ".join(sorted(
        p.name for carpeta in (CARPETA, SALIDA_WEB) for p in carpeta.iterdir()
        if p.suffix in {".blend", ".glb", ".usdz", ".webp"})))


main()
