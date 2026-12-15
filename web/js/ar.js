/* =========================================================
   Ciudad Limpia — página de realidad aumentada (ar/index.html)
   ---------------------------------------------------------
   El modelo 3D vive en web/ar/modelo/ (basurero.glb, .usdz y
   poster.webp). Si todavía no está publicado, se queda el aviso
   «Modelo 3D próximamente»; cuando llegue, se muestra solo.
   ========================================================= */
(function () {
  "use strict";

  var visor = document.getElementById("visor");
  var espera = document.getElementById("ar-espera");
  var aviso = document.getElementById("ar-aviso");
  if (!visor) return;

  function mostrarEspera() {
    visor.hidden = true;
    espera.hidden = false;
    aviso.hidden = true;
  }

  function mostrarModelo() {
    visor.setAttribute("poster", visor.dataset.poster);
    visor.setAttribute("ios-src", visor.dataset.iosSrc);
    visor.setAttribute("src", visor.dataset.src);
    espera.hidden = true;
    visor.hidden = false;
  }

  visor.addEventListener("error", mostrarEspera);

  // Sin RA (computadora o celular sin soporte): se explica cómo verlo en la calle.
  visor.addEventListener("load", function () {
    aviso.hidden = Boolean(visor.canActivateAR);
  });

  // Solo se carga el modelo si el archivo existe en el servidor.
  fetch(visor.dataset.src, { method: "HEAD", cache: "no-store" })
    .then(function (r) { if (r.ok) mostrarModelo(); else mostrarEspera(); })
    .catch(mostrarEspera);
})();
