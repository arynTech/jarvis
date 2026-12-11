// Web móvil privada de Jarvis. Sin bibliotecas ni nada de fuera.
// Seguridad en el navegador: nunca se pinta HTML que venga de los datos (todo va con textContent), la ficha CSRF
// solo vive en memoria y todas las peticiones que cambian algo la llevan.
"use strict";

const estado = { csrf: "", pestana: "inicio", resumen: null, temporizador: 0 };

// ---------------------------------------------------------------- utilidades
function el(etiqueta, attrs, ...hijos) {
  const n = document.createElement(etiqueta);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "clase") n.className = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else if (k === "texto") n.textContent = v;
    else if (k === "ancho") n.style.width = v;  // por CSSOM: la CSP no deja atributos style="…"
    else n.setAttribute(k, v === true ? "" : String(v));
  }
  for (const h of hijos.flat()) {
    if (h === null || h === undefined || h === false) continue;
    n.append(h instanceof Node ? h : document.createTextNode(String(h)));
  }
  return n;
}
const $ = (id) => document.getElementById(id);
function pintar(...nodos) {
  const v = $("vista");
  v.replaceChildren(...nodos.flat().filter((n) => n !== null && n !== undefined && n !== false));
  window.scrollTo(0, 0);
}

function toast(texto, error) {
  const t = $("toast");
  t.textContent = texto;
  t.className = "toast" + (error ? " error" : "");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.add("oculto"), 3500);
}

function hora(ts) {
  const d = typeof ts === "number" ? new Date(ts * 1000) : new Date(ts);
  if (isNaN(d)) return "";
  const hoy = new Date();
  const mismoDia = d.toDateString() === hoy.toDateString();
  const hm = d.toLocaleTimeString("es-ES", { hour: "2-digit", minute: "2-digit" });
  return mismoDia ? hm : d.toLocaleDateString("es-ES", { weekday: "short", day: "numeric", month: "short" }) + " " + hm;
}
function falta(iso) {
  const d = new Date(iso);
  if (isNaN(d)) return "";
  let min = Math.round((d - new Date()) / 60000);
  if (min <= 0) return "ya";
  const dias = Math.floor(min / 1440); min -= dias * 1440;
  const h = Math.floor(min / 60); min -= h * 60;
  return "en " + (dias ? dias + " d " : "") + (h ? h + " h " : "") + (dias ? "" : min + " min");
}

// ---------------------------------------------------------------- base64url y WebAuthn
function deB64u(s) {
  s = s.replace(/-/g, "+").replace(/_/g, "/");
  while (s.length % 4) s += "=";
  return Uint8Array.from(atob(s), (c) => c.charCodeAt(0)).buffer;
}
function aB64u(buf) {
  const b = new Uint8Array(buf);
  let s = "";
  for (const x of b) s += String.fromCharCode(x);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}
function opcionesAlta(o) {
  o.challenge = deB64u(o.challenge);
  o.user.id = deB64u(o.user.id);
  (o.excludeCredentials || []).forEach((c) => (c.id = deB64u(c.id)));
  return o;
}
function opcionesEntrada(o) {
  o.challenge = deB64u(o.challenge);
  (o.allowCredentials || []).forEach((c) => (c.id = deB64u(c.id)));
  return o;
}
function credencialJSON(c) {
  const r = c.response;
  const out = { id: c.id, rawId: aB64u(c.rawId), type: c.type, clientExtensionResults: {},
                authenticatorAttachment: c.authenticatorAttachment || undefined, response: {} };
  out.response.clientDataJSON = aB64u(r.clientDataJSON);
  if (r.attestationObject) {
    out.response.attestationObject = aB64u(r.attestationObject);
    if (r.getTransports) out.response.transports = r.getTransports();
  } else {
    out.response.authenticatorData = aB64u(r.authenticatorData);
    out.response.signature = aB64u(r.signature);
    if (r.userHandle) out.response.userHandle = aB64u(r.userHandle);
  }
  return out;
}

// ---------------------------------------------------------------- red
async function api(ruta, cuerpo, metodo) {
  const opciones = { method: metodo || (cuerpo === undefined ? "GET" : "POST"), credentials: "same-origin",
                     headers: {}, cache: "no-store" };
  if (opciones.method !== "GET") {
    opciones.headers["Content-Type"] = "application/json";
    if (estado.csrf) opciones.headers["X-CSRF-Token"] = estado.csrf;
    opciones.body = JSON.stringify(cuerpo || {});
  }
  let r;
  try { r = await fetch(ruta, opciones); } catch (e) { throw new Error("Sin conexión con el PC. ¿Está encendido y con Tailscale?"); }
  let datos = {};
  try { datos = await r.json(); } catch (e) { /* sin cuerpo */ }
  if (r.status === 401 && datos.fase === "entrar") { estado.csrf = ""; arrancar(); throw new Error(datos.error); }
  if (r.status === 423) { pantallaPanico(); throw new Error(datos.error); }
  if (!r.ok) throw new Error(datos.error || "Algo ha fallado (" + r.status + ").");
  return datos;
}

function instalada() {
  return window.navigator.standalone === true || window.matchMedia("(display-mode: standalone)").matches;
}

// ---------------------------------------------------------------- arranque
async function arrancar() {
  clearInterval(estado.temporizador);
  $("pestanas").classList.add("oculto");
  $("barra-der").textContent = "";
  let e;
  try { e = await api("/api/estado"); } catch (err) { pintar(el("p", { clase: "cargando", texto: err.message })); return; }
  if (e.fase === "panico") return pantallaPanico();
  if (e.fase === "dentro") { estado.csrf = e.csrf; globo(e.sin_ver); return entrarEnApp(); }
  if (e.fase === "alta_llave") return pantallaAltaLlave();
  if (e.fase === "entrar") return pantallaEntrar(e.bloqueado_s);
  return pantallaAlta(e.bloqueado_s);
}

function pantallaPanico() {
  $("pestanas").classList.add("oculto");
  pintar(el("div", { clase: "pantalla-entrada centro" },
    el("div", { clase: "logo" }),
    el("h1", { texto: "Web cerrada" }),
    el("p", { clase: "suave", texto: "Se ha pulsado el botón de pánico. Todas las sesiones y aparatos están anulados." }),
    el("p", { clase: "suave", texto: "Para volver a abrirla, en el PC: python -m jarvis.movil --rearmar y luego --alta." })));
}

function cajaBloqueo(seg) {
  if (!seg) return null;
  const min = Math.ceil(seg / 60);
  return el("div", { clase: "aviso-caja", texto: "Bloqueada por intentos fallidos: espera " + (seg < 60 ? seg + " s." : min + " min.") });
}

// ---------------------------------------------------------------- alta (primera vez en este iPhone)
function pantallaAlta(bloqueado) {
  const codigo = el("input", { type: "text", id: "codigo-alta", autocomplete: "off", autocapitalize: "characters",
                               spellcheck: "false", placeholder: "XXXXX-XXXXX", maxlength: "12" });
  const nombre = el("input", { type: "text", id: "nombre-disp", value: "iPhone", maxlength: "40", autocomplete: "off" });
  const boton = el("button", { type: "button", clase: "boton principal ancho", texto: "Dar de alta con Face ID" });
  boton.addEventListener("click", async () => {
    boton.disabled = true;
    let r;
    try {
      r = await api("/api/alta/inicio", { codigo: codigo.value, nombre: nombre.value });
    } catch (err) { toast(err.message, true); boton.disabled = false; return; }
    pantallaAltaLlave();  // el código del PC ya está gastado: fuera esta pantalla para no mandarlo dos veces
    crearLlave(r.opciones);
  });
  pintar(el("div", { clase: "pantalla-entrada" },
    el("div", { clase: "logo" }),
    el("h1", { clase: "centro", texto: "Dar de alta este iPhone" }),
    instalada() ? null : el("div", { clase: "aviso-caja",
      texto: "Primero instálala: en Safari, botón Compartir → «Añadir a pantalla de inicio», y ábrela desde el icono. " +
             "El alta hecha en Safari no vale para el icono." }),
    cajaBloqueo(bloqueado),
    el("div", { clase: "tarjeta" },
      el("p", { clase: "suave peque", texto: "En el PC, en la carpeta de Jarvis, ejecuta: .venv\\Scripts\\python.exe -m jarvis.movil --alta y escribe aquí el código que sale (vale 10 minutos)." }),
      el("label", { for: "codigo-alta", texto: "Código de alta del PC" }), codigo,
      el("label", { for: "nombre-disp", texto: "Nombre de este aparato" }), nombre,
      el("p", { clase: "suave peque", texto: AYUDA_LLAVE }),
      el("p", {}, boton))));
}

const AYUDA_LLAVE = "Cuando el iPhone pregunte dónde guardar la llave, elige «Contraseñas» (no Microsoft ni Google " +
  "Authenticator). La llave no te da ningún código: es lo que te deja entrar con Face ID.";

// Crea la llave de Face ID del alta; si falla (se guardó en una app que no vale, se canceló…), se puede repetir
async function crearLlave(opciones) {
  try {
    const cred = await navigator.credentials.create({ publicKey: opcionesAlta(opciones) });
    const r2 = await api("/api/alta/llave", { credencial: credencialJSON(cred) });
    estado.csrf = r2.csrf;
    toast("iPhone dado de alta.");
    entrarEnApp();
  } catch (err) {
    toast(err.name === "NotAllowedError" ? "No se ha guardado la llave. Vuelve a intentarlo eligiendo «Contraseñas»." : err.message, true);
    if (!/caducad|Demasiados|Bloqueado/.test(err.message || "")) pantallaAltaLlave();
    else setTimeout(arrancar, 1500);
  }
}

function pantallaAltaLlave() {
  const boton = el("button", { type: "button", clase: "boton principal ancho", texto: "Crear llave de Face ID" });
  boton.addEventListener("click", async () => {
    boton.disabled = true;
    try { const r = await api("/api/alta/reintentar", {}); crearLlave(r.opciones); }
    catch (err) { toast(err.message, true); setTimeout(arrancar, 1500); }
  });
  pintar(el("div", { clase: "pantalla-entrada" },
    el("div", { clase: "logo" }),
    el("h1", { clase: "centro", texto: "Paso 2: llave de Face ID" }),
    el("div", { clase: "tarjeta" },
      el("p", { texto: "El código del PC ya está bien." }),
      el("div", { clase: "aviso-caja", texto: AYUDA_LLAVE }),
      el("p", {}, boton))));
}

// ---------------------------------------------------------------- entrar
function pantallaEntrar(bloqueado) {
  const boton = el("button", { type: "button", clase: "boton principal ancho", texto: "Entrar con Face ID" });
  boton.addEventListener("click", async () => {
    boton.disabled = true;
    try {
      const r = await api("/api/entrar/inicio", {});
      const cred = await navigator.credentials.get({ publicKey: opcionesEntrada(r.opciones) });
      const r2 = await api("/api/entrar/llave", { credencial: credencialJSON(cred) });
      estado.csrf = r2.csrf;
      entrarEnApp();
    } catch (err) {
      toast(err.name === "NotAllowedError" ? "Face ID cancelado." : err.message, true);
      boton.disabled = false;
    }
  });
  pintar(el("div", { clase: "pantalla-entrada centro" },
    el("div", { clase: "logo" }),
    el("h1", { texto: "Jarvis" }),
    el("p", { clase: "suave", texto: "Entra con Face ID." }),
    cajaBloqueo(bloqueado),
    el("p", {}, boton)));
}

// ---------------------------------------------------------------- dentro
function entrarEnApp() {
  $("pestanas").classList.remove("oculto");
  const desdeEnlace = (location.hash || "").replace("#", "");
  if (["inicio", "avisos", "seguridad"].includes(desdeEnlace)) estado.pestana = desdeEnlace;
  irA(estado.pestana);
  clearInterval(estado.temporizador);
  estado.temporizador = setInterval(() => {
    if (document.visibilityState === "visible" && estado.pestana === "inicio") cargarInicio(true);
  }, 60000);
}

function irA(p) {
  estado.pestana = p;
  document.querySelectorAll(".pestanas button").forEach((b) => b.classList.toggle("activa", b.dataset.pestana === p));
  history.replaceState(null, "", "#" + p);
  ({ inicio: cargarInicio, avisos: cargarAvisos, seguridad: cargarSeguridad })[p]();
}

function globo(n) {
  const g = $("globo");
  g.textContent = n > 99 ? "99+" : String(n || "");
  g.classList.toggle("oculto", !n);
}

// ---------------------------------------------------------------- inicio
async function cargarInicio(silencioso) {
  if (!silencioso) pintar(el("p", { clase: "cargando", texto: "Cargando…" }));
  let r;
  try { r = await api("/api/resumen"); } catch (err) { if (!silencioso) pintar(el("p", { clase: "cargando", texto: err.message })); return; }
  if (estado.pestana !== "inicio") return;
  estado.resumen = r;
  globo(r.sin_ver);
  $("barra-der").textContent = "Actualizado " + hora(r.ahora);
  pintar(
    r.telegram
      ? el("a", { clase: "boton telegram", href: r.telegram, target: "_blank", rel: "noopener noreferrer", texto: "Pedirle algo a Jarvis (Telegram)" })
      : el("div", { clase: "aviso-caja", texto: "Telegram no está conectado en el PC: no hay botón para pedirle cosas a Jarvis." }),
    tarjetaEstado(r.pc, r.jarvis),
    tarjetaRecordatorios(r.recordatorios));
}

function tarjetaEstado(pc, j) {
  const encendido = (j && j.en_marcha) ? el("span", { clase: "etiqueta bien", texto: "abierto" })
    : (j && j.en_marcha === false) ? el("span", { clase: "etiqueta mal", texto: "cerrado" })
    : el("span", { clase: "etiqueta", texto: "no sé" });
  const datos = [];
  if (pc.encendido_h !== undefined) datos.push(el("div", { clase: "dato" }, el("b", { texto: pc.encendido_h + " h" }), el("span", { texto: "encendido" })));
  if (pc.memoria_pct !== undefined) datos.push(el("div", { clase: "dato" }, el("b", { texto: pc.memoria_pct + " %" }), el("span", { texto: "memoria en uso" })));
  if (pc.disco_libre_gb !== undefined) datos.push(el("div", { clase: "dato" }, el("b", { texto: pc.disco_libre_gb + " GB" }), el("span", { texto: "libres en disco" })));
  if (pc.bateria_pct !== undefined) datos.push(el("div", { clase: "dato" }, el("b", { texto: pc.bateria_pct + " %" }), el("span", { texto: pc.enchufado ? "batería (enchufado)" : "batería" })));
  return el("div", { clase: "tarjeta" },
    el("h2", { texto: "PC y Jarvis" }),
    el("div", { clase: "fila" }, el("span", { texto: "Jarvis" }), encendido),
    j && j.ultima_actividad ? el("p", { clase: "suave peque", texto: "Última actividad: " + hora(j.ultima_actividad) }) : null,
    el("p", { clase: "suave peque", texto: pc.nombre ? "Equipo: " + pc.nombre : "" }),
    el("div", { clase: "rejilla" }, datos));
}

function tarjetaRecordatorios(lista) {
  if (!lista || !lista.length) return null;
  return el("div", { clase: "tarjeta" }, el("h2", { texto: "Recordatorios de Jarvis" }),
    el("ul", { clase: "lista" }, lista.map((a) => el("li", {},
      el("span", { clase: "etiqueta", texto: hora(a.cuando) }), a.texto, a.repite ? el("span", { clase: "suave peque", texto: " (" + a.repite + ")" }) : null))));
}

// ---------------------------------------------------------------- avisos
async function cargarAvisos() {
  pintar(el("p", { clase: "cargando", texto: "Cargando…" }));
  let r;
  try { r = await api("/api/avisos"); } catch (err) { pintar(el("p", { clase: "cargando", texto: err.message })); return; }
  globo(r.sin_ver);
  const permiso = "Notification" in window ? Notification.permission : "no";
  const activar = el("button", { type: "button", clase: "boton principal ancho", texto: "Activar avisos en este iPhone", onclick: activarPush });
  pintar(
    el("h1", { texto: "Avisos" }),
    el("div", { clase: "tarjeta" },
      permiso === "granted" ? el("p", { texto: "Avisos activados en este aparato." }) : activar,
      permiso === "no" ? el("p", { clase: "suave peque", texto: "Este navegador no admite avisos. En el iPhone: instala la web en la pantalla de inicio (iOS 16.4 o más) y ábrela desde el icono." }) : null,
      el("p", { clase: "suave peque", texto: "Importante: una notificación normal. Urgente: se repite cada minuto hasta que la abras (15 min como mucho). Ojo: con el iPhone en silencio o en No molestar, las de una web no suenan; eso solo lo puede hacer una app con «Alertas críticas»." }),
      el("div", { clase: "rejilla" },
        el("button", { type: "button", clase: "boton mini", texto: "Probar importante", onclick: () => probar(false) }),
        el("button", { type: "button", clase: "boton mini", texto: "Probar urgente", onclick: () => probar(true) })),
      permiso === "granted" ? el("p", {}, el("button", { type: "button", clase: "boton mini", texto: "Reenganchar avisos", onclick: activarPush })) : null),
    el("div", { clase: "fila" }, el("h2", { texto: "Historial" }),
      r.sin_ver ? el("button", { type: "button", clase: "boton mini", texto: "Marcar todo visto", onclick: async () => { await api("/api/avisos/todos-vistos", {}); cargarAvisos(); } }) : null),
    r.avisos.length ? el("ul", { clase: "lista" }, r.avisos.map((a) => el("li", { clase: a.visto ? "" : "no-visto " + a.nivel },
      el("div", { clase: "fila" }, el("span", {}, el("span", { clase: "etiqueta " + a.nivel, texto: a.nivel }), el("span", { clase: "suave peque", texto: hora(a.creado) })),
        a.visto ? null : el("button", { type: "button", clase: "boton mini", texto: "Visto", onclick: async () => { await api("/api/avisos/" + a.id + "/visto", {}); cargarAvisos(); } })),
      el("b", { texto: a.titulo }), el("p", { texto: a.texto }),
      a.enlace ? el("a", { href: a.enlace, target: "_blank", rel: "noopener noreferrer", texto: "Abrir enlace" }) : null)))
      : el("p", { clase: "suave", texto: "Aún no ha llegado ningún aviso." }));
}

async function activarPush() {
  try {
    if (!("serviceWorker" in navigator) || !("PushManager" in window)) throw new Error("Este navegador no admite avisos. Abre la web desde el icono de la pantalla de inicio.");
    const permiso = await Notification.requestPermission();
    if (permiso !== "granted") throw new Error("Sin permiso para avisos. Actívalo en Ajustes → Notificaciones → Jarvis.");
    const reg = await navigator.serviceWorker.ready;
    const { clave } = await api("/api/push/clave");
    let sub = await reg.pushManager.getSubscription();
    if (sub) await sub.unsubscribe();
    sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: deB64u(clave) });
    await api("/api/push/suscribir", { sub: sub.toJSON() });
    toast("Avisos activados.");
    cargarAvisos();
  } catch (err) { toast(err.message, true); }
}

async function probar(urgente) {
  try { const r = await api("/api/push/prueba", { urgente }); toast(r.texto); setTimeout(cargarAvisos, 1500); }
  catch (err) { toast(err.message, true); }
}

// ---------------------------------------------------------------- seguridad
async function cargarSeguridad() {
  pintar(el("p", { clase: "cargando", texto: "Cargando…" }));
  let r;
  try { r = await api("/api/seguridad"); } catch (err) { pintar(el("p", { clase: "cargando", texto: err.message })); return; }
  const panico = el("button", { type: "button", clase: "boton panico", texto: "PÁNICO: cerrar todo ya" });
  panico.addEventListener("click", async () => {
    if (!confirm("¿Cerrar TODO? Se anulan todas las sesiones y todos los aparatos, se quita el túnel y la web queda cerrada hasta rearmarla en el PC.")) return;
    if (!confirm("Seguro: ¿pulsar pánico?")) return;
    try { await api("/api/panico", { confirmar: "PANICO" }); } catch (err) { /* la respuesta ya puede ser 423 */ }
    pantallaPanico();
  });
  pintar(
    el("h1", { texto: "Seguridad" }),
    el("div", { clase: "tarjeta" },
      el("p", { texto: "La sesión se cierra tras " + Math.round(r.caduca_inactividad_s / 60) + " min sin usarla." }),
      r.bloqueado_s ? el("div", { clase: "aviso-caja", texto: "Ahora mismo hay un bloqueo por intentos fallidos." }) : null,
      el("p", { clase: r.registro_ok ? "suave peque" : "", texto: r.registro_ok ? "Registro de accesos íntegro (" + r.registro_n + " líneas)." : "¡OJO! El registro de accesos se ha alterado." }),
      el("div", { clase: "rejilla" },
        el("button", { type: "button", clase: "boton", texto: "Salir", onclick: async () => { try { await api("/api/salir", {}); } catch (e) { /* ya fuera */ } estado.csrf = ""; arrancar(); } }),
        el("button", { type: "button", clase: "boton", texto: "Actualizar", onclick: cargarSeguridad }))),
    el("h2", { texto: "Aparatos autorizados" }),
    el("div", { clase: "tarjeta" }, el("ul", { clase: "lista" }, r.dispositivos.filter((d) => d.activo).map((d) => el("li", {},
      el("div", { clase: "fila" },
        el("span", {}, el("b", { texto: d.nombre }), d.id === r.este ? el("span", { clase: "etiqueta bien", texto: "este" }) : null,
          d.revocado ? el("span", { clase: "etiqueta mal", texto: "revocado" }) : null),
        d.revocado ? null : el("button", { type: "button", clase: "boton mini peligro", texto: "Revocar", onclick: async () => {
          if (!confirm("¿Revocar «" + d.nombre + "»? Tendrá que darse de alta otra vez desde el PC.")) return;
          try { const x = await api("/api/dispositivos/" + encodeURIComponent(d.id) + "/revocar", {}); toast("Revocado."); if (x.era_este) arrancar(); else cargarSeguridad(); }
          catch (err) { toast(err.message, true); } } })),
      el("p", { clase: "suave peque", texto: "Alta " + hora(d.creado) + " · último acceso " + (d.ultimo ? hora(d.ultimo) : "nunca") + " · avisos " + (d.push ? "sí" : "no") }))))),
    el("h2", { texto: "Últimos accesos" }),
    el("div", { clase: "tarjeta" }, el("ul", { clase: "lista" }, r.accesos.map((a) => el("li", {},
      el("div", { clase: "fila" }, el("span", {}, el("span", { clase: "etiqueta " + (a.ok ? "bien" : "mal"), texto: a.evento })), el("span", { clase: "suave peque", texto: hora(a.ts) })),
      a.detalle ? el("p", { clase: "suave peque", texto: a.detalle }) : null)))),
    el("h2", { texto: "Emergencia" }),
    el("div", { clase: "tarjeta" }, el("p", { clase: "suave peque", texto: "Si pierdes el iPhone o ves algo raro. También desde el PC: python -m jarvis.movil --panico" }), panico));
}

// ---------------------------------------------------------------- inicio de la página
document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll(".pestanas button").forEach((b) => b.addEventListener("click", () => irA(b.dataset.pestana)));
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
  if ("serviceWorker" in navigator) navigator.serviceWorker.addEventListener("message", (ev) => {
    if (ev.data && ev.data.tipo === "abrir-avisos" && estado.csrf) irA("avisos");
  });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && estado.csrf) api("/api/estado").then((e) => { if (e.fase !== "dentro") arrancar(); }).catch(() => {});
  });
  arrancar();
});
