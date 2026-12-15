# Realidad aumentada — Ciudad Limpia

Lo que pide la consigna (punto 6):

1. **Modelo 3D** sencillo del basurero con la caja del sensor y el panel solar, hecho en
   Blender o Tinkercad, exportado en GLB y en USDZ (iPhone). ✅ Hecho.
2. **Página** con el modelo en `<model-viewer>` de Google y el botón
   «Verlo en su calle (RA)». ⏳ Pendiente.
3. **Código QR** que lleve a la página, para la presentación. ⏳ Pendiente.
4. **Prueba** en por lo menos un Android. ⏳ Pendiente.

## Modelo 3D (`modelo/`)

| Archivo | Para qué |
|---|---|
| `basurero.py` | Script de Blender que arma el modelo y genera todo lo demás |
| `basurero.blend` | Para abrirlo y retocarlo en Blender |
| `basurero.glb` | model-viewer (web y Android: WebXR / Scene Viewer) → atributo `src` |
| `basurero.usdz` | Quick Look en iPhone → atributo `ios-src` |
| `poster.webp` | Imagen mientras carga el modelo → atributo `poster` |

Qué tiene: contenedor verde de 60 × 60 × 100 cm (la altura del basurero 1 en
`backend/db.py`) con base, tapa, manija y la franja «CIUDAD LIMPIA»; en la tapa, la caja
del sensor con la placa del HC-SR04 y los LEDs verde, amarillo, rojo y azul (los mismos
del firmware de `wokwi/`); atrás, un poste con el panel solar inclinado 30° hacia el
frente. Colores de `web/css/styles.css`.

Escala real en metros (65 × 70 cm de base y 1,54 m de alto con el panel), origen en el
piso: en RA aparece apoyado en el suelo y de su tamaño. GLB y USDZ con Y hacia arriba,
sin cámaras ni luces.

### Regenerarlo

Con Blender 4.2 o superior (se probó con 5.3.1), desde la raíz del repo:

```powershell
& "C:\Program Files\Blender Foundation\Blender 5.3\blender.exe" -b --factory-startup -P web/ar/modelo/basurero.py
```

Reescribe los cuatro archivos. Medidas y colores están arriba en el script. Si se
retoca a mano el `.blend`, exportar con *File → Export → glTF 2.0 (.glb)* y
*Universal Scene Description (.usdz)* desmarcando cámaras, luces y mundo, con Y hacia
arriba; ojo: correr el script de nuevo pisa esos cambios.

`tests/test_modelo_ar.py` revisa que los archivos estén, que el GLB sea válido y a escala
real, y que el USDZ no esté comprimido (Quick Look lo exige).

## Siguientes pasos (para quien siga)

- **Página `web/ar/index.html`** con `<model-viewer>` (versión fijada desde CDN):
  `src="modelo/basurero.glb"`, `ios-src="modelo/basurero.usdz"`,
  `poster="modelo/poster.webp"`, `ar ar-modes="webxr scene-viewer quick-look"`,
  `ar-placement="floor"`, `ar-scale="fixed"` (para que no se pueda achicar ni agrandar:
  tamaño real), `camera-controls`, y un `<button slot="ar-button">Verlo en su calle
  (RA)</button>`. En computadora el botón no aparece: mostrar un aviso para abrirla en
  el celular.
- **QR** a `https://tecnologiasemergentes1.github.io/ProyectoEmergente_3/ar/`. Hoy esa
  URL da 404: GitHub Pages solo publica desde `main` y un administrador debe activarlo
  (ver `web/README.md`).
- **Probar en Android** antes del merge: la RA necesita HTTPS; se puede servir `web/`
  en local y exponerlo con un túnel temporal. Anotar fecha, hora, celular, resultado
  y captura para el documento.
- Avisar al compañero de la página principal para que enlace `/ar/` desde `index.html`.
