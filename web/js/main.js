/* =========================================================
   Ciudad Limpia — interacción de la página
   ========================================================= */
(function () {
  "use strict";

  /* -------------------------------------------------------
     CONFIGURACIÓN (MARCADORES)
     -------------------------------------------------------
     CONTACT_URL: a dónde llevan todos los botones de contacto.
       Ejemplos:
         "mailto:ventas@ciudadlimpia.hn?subject=Cotización%20Ciudad%20Limpia"
         "https://wa.me/504XXXXXXXX?text=Hola,%20quiero%20una%20cotización"
         "https://t.me/TuBotOUsuario"
         "https://forms.gle/xxxxxxxx"
       Vacío = los botones solo bajan a la sección de contacto.

     WOKWI_URL: enlace del proyecto de Wokwi a incrustar.
       Ejemplo: "https://wokwi.com/projects/123456789012345678"
       Vacío = se muestra el aviso "Simulador próximamente".
     ------------------------------------------------------- */
  var CONFIG = {
    CONTACT_URL: "https://wa.me/50497774963?text=Hola,%20quiero%20una%20cotizaci%C3%B3n%20de%20Ciudad%20Limpia",
    WOKWI_URL: "https://wokwi.com/projects/480266379399002113"
  };

  /* ---------- Botones de contacto ---------- */
  if (CONFIG.CONTACT_URL) {
    var externo = /^https?:/i.test(CONFIG.CONTACT_URL);
    document.querySelectorAll("[data-contact]").forEach(function (btn) {
      btn.setAttribute("href", CONFIG.CONTACT_URL);
      if (externo) {
        btn.setAttribute("target", "_blank");
        btn.setAttribute("rel", "noopener");
      }
    });
  }

  /* ---------- Eventos de Analytics (data-track) ---------- */
  document.querySelectorAll("[data-track]").forEach(function (el) {
    el.addEventListener("click", function () {
      if (typeof window.trackEvent === "function") {
        window.trackEvent(el.getAttribute("data-track"), {
          link_text: el.textContent.trim(),
          link_url: el.getAttribute("href") || ""
        });
      }
    });
  });

  /* ---------- Menú móvil ---------- */
  var toggle = document.querySelector(".nav-toggle");
  var nav = document.getElementById("menu");

  function cerrarMenu() {
    nav.classList.remove("is-open");
    toggle.setAttribute("aria-expanded", "false");
    toggle.setAttribute("aria-label", "Abrir menú");
  }

  toggle.addEventListener("click", function () {
    var abierto = nav.classList.toggle("is-open");
    toggle.setAttribute("aria-expanded", String(abierto));
    toggle.setAttribute("aria-label", abierto ? "Cerrar menú" : "Abrir menú");
  });

  nav.querySelectorAll("a").forEach(function (a) {
    a.addEventListener("click", cerrarMenu);
  });

  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") cerrarMenu();
  });

  /* ---------- Sombra del encabezado al hacer scroll ---------- */
  var header = document.querySelector(".header");
  function onScroll() {
    header.classList.toggle("is-scrolled", window.scrollY > 10);
  }
  window.addEventListener("scroll", onScroll, { passive: true });
  onScroll();

  /* ---------- Simulador Wokwi (carga diferida) ---------- */
  var contenedorWokwi = document.getElementById("wokwi");

  function cargarWokwi() {
    if (!CONFIG.WOKWI_URL || !contenedorWokwi || contenedorWokwi.dataset.cargado) return;
    contenedorWokwi.dataset.cargado = "1";
    var iframe = document.createElement("iframe");
    iframe.src = CONFIG.WOKWI_URL;
    iframe.title = "Simulador Wokwi: ESP32 con sensor HC-SR04";
    iframe.loading = "lazy";
    iframe.allow = "fullscreen";
    contenedorWokwi.innerHTML = "";
    contenedorWokwi.appendChild(iframe);
  }

  /* ---------- Animación de aparición ---------- */
  var animables = document.querySelectorAll(".step, .feature, .price-card, .demo__video, .demo__sim");
  animables.forEach(function (el) { el.classList.add("reveal"); });

  if ("IntersectionObserver" in window) {
    var observer = new IntersectionObserver(function (entradas) {
      entradas.forEach(function (entrada) {
        if (!entrada.isIntersecting) return;
        if (entrada.target === contenedorWokwi) {
          cargarWokwi();
        } else {
          entrada.target.classList.add("is-visible");
        }
        observer.unobserve(entrada.target);
      });
    }, { rootMargin: "0px 0px -10% 0px" });

    animables.forEach(function (el) { observer.observe(el); });
    if (CONFIG.WOKWI_URL && contenedorWokwi) observer.observe(contenedorWokwi);
  } else {
    animables.forEach(function (el) { el.classList.add("is-visible"); });
    cargarWokwi();
  }

  /* ---------- Año del pie de página ---------- */
  var year = document.getElementById("year");
  if (year) year.textContent = new Date().getFullYear();
})();
