# Página web comercial — Ciudad Limpia

Sitio estático (HTML5, CSS3 y JavaScript, sin frameworks ni compilación).

## Estructura

```
web/
├── index.html          página única: hero, cómo funciona, beneficios, demo, precios, contacto
├── css/styles.css      estilos y diseño responsivo
├── js/main.js          menú móvil, botones de contacto, simulador Wokwi, animaciones
├── js/analytics.js     Google Analytics 4 y eventos de clic
└── assets/             logo y favicon (SVG)
```

## Verla en local

Abre `web/index.html` en el navegador, o levanta un servidor (recomendado, para que
el video y los iframes se comporten igual que en producción):

```powershell
python -m http.server 8000 --directory web
# http://localhost:8000
```

## Marcadores por completar

| Qué | Archivo | Variable |
|-----|---------|----------|
| ID de Google Analytics | `js/analytics.js` | `GA_MEASUREMENT_ID` (formato `G-XXXXXXXXXX`) |
| Destino del botón de contacto | `js/main.js` | `CONFIG.CONTACT_URL` (`mailto:`, `https://wa.me/504...`, Telegram o formulario) |
| Proyecto de Wokwi | `js/main.js` | `CONFIG.WOKWI_URL` (`https://wokwi.com/projects/...`) |

Mientras estén vacíos o con el marcador:
- Analytics no carga nada de Google; los eventos se muestran en la consola del navegador.
- Los botones de contacto bajan a la sección de contacto.
- El simulador muestra el aviso "Simulador próximamente".

Al poner el enlace de Wokwi, revisa que el proyecto sea público y que se vea dentro de
la página; si el iframe sale en blanco, prueba el enlace de inserción que ofrece Wokwi
para ese proyecto.

### Eventos que se registran en Analytics

`contacto_menu`, `contacto_hero`, `contacto_precios`, `contacto_cta`, `ver_demo`, `video_youtube`
(atributos `data-track` en `index.html`).

## Publicación (GitHub Pages)

El workflow `.github/workflows/pages.yml` publica la carpeta `web/` cada vez que hay
cambios en `web/` en la rama `main` (o a mano desde la pestaña Actions → "Publicar página web").

Configuración única (la debe hacer un administrador del repositorio):
**Settings → Pages → Build and deployment → Source: GitHub Actions**.

La URL queda como `https://<organizacion>.github.io/<repositorio>/`.
