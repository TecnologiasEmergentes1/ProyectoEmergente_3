/* =========================================================
   Google Analytics 4
   ---------------------------------------------------------
   MARCADOR: reemplaza G-XXXXXXXXXX por tu ID de medición
   (Google Analytics → Administrar → Flujos de datos → Web).
   Mientras sea el marcador, no se carga nada de Google y los
   eventos solo se muestran en la consola del navegador.
   ========================================================= */
(function () {
  "use strict";

  var GA_MEASUREMENT_ID = "G-XXXXXXXXXX"; // <-- MARCADOR

  var configurado = /^G-[A-Z0-9]+$/.test(GA_MEASUREMENT_ID) &&
                    GA_MEASUREMENT_ID !== "G-XXXXXXXXXX";

  window.dataLayer = window.dataLayer || [];
  function gtag() { window.dataLayer.push(arguments); }
  window.gtag = gtag;

  if (configurado) {
    var s = document.createElement("script");
    s.async = true;
    s.src = "https://www.googletagmanager.com/gtag/js?id=" + GA_MEASUREMENT_ID;
    document.head.appendChild(s);

    gtag("js", new Date());
    gtag("config", GA_MEASUREMENT_ID);
  }

  /**
   * Registra un evento personalizado (clic en contacto, ver demo, etc.).
   * Se usa desde main.js con los atributos data-track del HTML.
   */
  window.trackEvent = function (nombre, parametros) {
    if (configurado) {
      gtag("event", nombre, parametros || {});
    } else if (window.console) {
      console.info("[Analytics sin configurar] evento:", nombre, parametros || {});
    }
  };
})();
