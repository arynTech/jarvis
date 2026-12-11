// Service worker de la web móvil: solo recibe avisos push y los enseña. No guarda nada en caché
// (los datos de Jarvis nunca se quedan copiados en el iPhone).
"use strict";

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (ev) => ev.waitUntil(self.clients.claim()));

self.addEventListener("push", (ev) => {
  let a = {};
  try { a = ev.data ? ev.data.json() : {}; } catch (e) { a = { titulo: "Jarvis", texto: ev.data ? ev.data.text() : "" }; }
  const urgente = a.nivel === "urgente";
  ev.waitUntil((async () => {
    // Un urgente que se repite: quita la notificación anterior del mismo aviso y pone una nueva (que vuelva a sonar)
    const viejas = await self.registration.getNotifications();
    viejas.filter((n) => n.data && n.data.id === a.id).forEach((n) => n.close());
    await self.registration.showNotification(a.titulo || "Jarvis", {
      body: (urgente && a.vez > 1 ? "(" + a.vez + "ª vez) " : "") + (a.texto || ""),
      tag: "aviso-" + a.id + (urgente ? "-" + (a.vez || 1) : ""),
      icon: "/icono-192.png",
      badge: "/icono-192.png",
      requireInteraction: urgente,
      data: { id: a.id, ack: a.ack },
    });
  })());
});

self.addEventListener("notificationclick", (ev) => {
  ev.notification.close();
  const d = ev.notification.data || {};
  ev.waitUntil((async () => {
    if (d.id && d.ack) {  // que deje de repetirse: esta ficha solo sirve para marcar este aviso como visto
      try {
        await fetch("/api/avisos/ack", { method: "POST", headers: { "Content-Type": "application/json" },
                                         body: JSON.stringify({ id: d.id, ack: d.ack }), credentials: "same-origin" });
      } catch (e) { /* sin conexión: se repetirá hasta que la abras con red */ }
    }
    const ventanas = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const v of ventanas) {
      v.postMessage({ tipo: "abrir-avisos" });
      if ("focus" in v) return v.focus();
    }
    return self.clients.openWindow("/#avisos");
  })());
});
