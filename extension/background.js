// Jarvis en el Chrome de la persona: un puente entre Jarvis (Python, en este PC) y Chrome.
//
// Jarvis abre un servidor en ws://127.0.0.1:47391 y esta extensión se conecta a él. Jarvis le pide cosas
// ("abre una pestaña", "manda este comando de DevTools a esa pestaña") y la extensión las hace con chrome.tabs y
// chrome.debugger. Los clics van con Input.dispatchMouseEvent: llegan a la página como de verdad, pero no mueven el
// ratón ni traen Chrome delante, así que la persona puede seguir con lo suyo.
//
// Las pestañas de Jarvis van en un grupo «Jarvis» plegado, en segundo plano. Solo se engancha (debugger) a una
// pestaña mientras la usa y se suelta a los 20 s sin órdenes: así la barra de «Jarvis está depurando este
// navegador» sale lo menos posible.
//
// Cada perfil de Chrome con la extensión es una conexión aparte: al conectarse dice su cuenta de Google (y un id
// propio) y Jarvis elige en qué perfil abre cada web (clase, trabajo, personal…).

const URL = 'ws://127.0.0.1:47391/jarvis';
const IDLE_DETACH_MS = 20000;
const GROUP_TITLE = 'Jarvis';

let ws = null;
const attached = new Map(); // tabId -> temporizador para soltarla

// ------------------------------------------------------------------ conexión con Jarvis
function connect() {
  if (ws && (ws.readyState === WebSocket.CONNECTING || ws.readyState === WebSocket.OPEN)) return;
  try {
    ws = new WebSocket(URL);
  } catch (e) {
    ws = null;
    return;
  }
  ws.onopen = async () => {
    // Cada perfil de Chrome tiene su copia de la extensión: Jarvis los distingue por la cuenta de Google del perfil
    // (y, si no hay cuenta, por un id propio que se guarda en el perfil)
    let email = '';
    try {
      email = (await chrome.identity.getProfileUserInfo({accountStatus: 'ANY'})).email || '';
    } catch (e) {}
    let {jarvisId} = await chrome.storage.local.get('jarvisId');
    if (!jarvisId) {
      jarvisId = crypto.randomUUID();
      await chrome.storage.local.set({jarvisId});
    }
    send({hello: 'jarvis-extension', version: chrome.runtime.getManifest().version, email, id: jarvisId});
    chrome.action.setBadgeText({text: 'on'});
    chrome.action.setBadgeBackgroundColor({color: '#1a73e8'});
    tidyGroups().catch(() => {});
  };
  ws.onmessage = (m) => {
    let msg;
    try { msg = JSON.parse(m.data); } catch (e) { return; }
    handle(msg);
  };
  ws.onclose = () => {
    ws = null;
    chrome.action.setBadgeText({text: ''});
    setTimeout(connect, 3000); // si el service worker se duerme, lo despierta la alarma
  };
  ws.onerror = () => {};
}

function send(obj) {
  if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(obj));
}

// Con la conexión abierta, un mensaje cada 20 s mantiene despierto el service worker (Chrome 116+)
setInterval(() => send({op: 'ping'}), 20000);
// Sin conexión (Jarvis cerrado), cada 30 s vuelve a probar
chrome.alarms.create('jarvis', {periodInMinutes: 0.5});
chrome.alarms.onAlarm.addListener(connect);
chrome.runtime.onStartup.addListener(connect);
chrome.runtime.onInstalled.addListener(connect);
connect();

async function handle(msg) {
  if (msg.op === 'pong' || msg.id === undefined) return;
  const fn = OPS[msg.op];
  try {
    if (!fn) throw new Error('orden desconocida: ' + msg.op);
    const result = await fn(msg);
    send({id: msg.id, result: result === undefined ? {} : result});
  } catch (e) {
    send({id: msg.id, error: String((e && e.message) || e)});
  }
}

// ------------------------------------------------------------------ pestañas
async function jarvisGroups() {
  return new Set((await chrome.tabGroups.query({title: GROUP_TITLE})).map((g) => g.id));
}

function info(t, groups) {
  return {targetId: String(t.id), type: 'page', url: t.url || t.pendingUrl || '', title: t.title || '',
          active: t.active, windowId: t.windowId, jarvis: groups.has(t.groupId)};
}

async function normalWindow() {
  try {
    return await chrome.windows.getLastFocused({windowTypes: ['normal']});
  } catch (e) {
    return null;
  }
}

// Lo de los grupos va de uno en uno. Si Jarvis pedía varias pestañas a la vez, cada una miraba «¿hay grupo
// Jarvis?» antes de que la otra lo creara (y le pusiera el título), y cada una creaba el suyo: salían varios
// grupos «Jarvis» seguidos. En cola, la segunda ya encuentra el de la primera.
let groupQueue = Promise.resolve();
function serial(fn) {
  const run = groupQueue.then(fn);
  groupQueue = run.catch(() => {});
  return run;
}

// Chrome no deja tocar las pestañas mientras la persona arrastra una: se reintenta un momento después
async function retry(fn) {
  for (let i = 0; ; i++) {
    try {
      return await fn();
    } catch (e) {
      if (i >= 10 || !/dragging|cannot be edited right now/i.test(String((e && e.message) || e))) throw e;
      await new Promise((r) => setTimeout(r, 300));
    }
  }
}

// El grupo «Jarvis» de esa ventana (null si no hay). Se busca siempre en Chrome por título, nunca se recuerda en
// memoria: sirve igual tras dormirse el service worker o reiniciar Chrome. Si hay varios, mete sus pestañas en el
// primero y los demás desaparecen (Chrome quita un grupo cuando se queda sin pestañas).
async function windowGroup(windowId) {
  const [keep, ...rest] = await chrome.tabGroups.query({title: GROUP_TITLE, windowId});
  if (!keep) return null;
  for (const g of rest) {
    const ids = (await chrome.tabs.query({groupId: g.id})).map((t) => t.id);
    if (ids.length) await retry(() => chrome.tabs.group({groupId: keep.id, tabIds: ids})).catch(() => {});
  }
  return keep.id;
}

function putInGroup(tab) {
  return serial(async () => {
    let gid = await windowGroup(tab.windowId);
    if (gid !== null) {
      await retry(() => chrome.tabs.group({groupId: gid, tabIds: [tab.id]}));
    } else {
      gid = await retry(() => chrome.tabs.group({tabIds: [tab.id], createProperties: {windowId: tab.windowId}}));
    }
    // Sin el título, la próxima vez no lo encontraría y crearía otro: también se reintenta
    await retry(() => chrome.tabGroups.update(gid, {title: GROUP_TITLE, color: 'blue', collapsed: true}));
  });
}

// Al conectarse con Jarvis: junta los grupos «Jarvis» repetidos de cada ventana (los que dejó el fallo de antes)
function tidyGroups() {
  return serial(async () => {
    for (const w of await chrome.windows.getAll({windowTypes: ['normal']})) await windowGroup(w.id).catch(() => {});
  });
}

const OPS = {
  // Todas las pestañas (jarvis: si es del grupo de Jarvis)
  async tabs() {
    const groups = await jarvisGroups();
    return (await chrome.tabs.query({windowType: 'normal'})).map((t) => info(t, groups));
  },

  // La que tiene delante la persona
  async active() {
    const groups = await jarvisGroups();
    const [t] = await chrome.tabs.query({active: true, lastFocusedWindow: true, windowType: 'normal'});
    if (!t) return null;
    const w = await chrome.windows.get(t.windowId);
    return {...info(t, groups), focused: w.focused && w.state !== 'minimized'};
  },

  // Una pestaña nueva de Jarvis: en segundo plano, en su grupo plegado, sin quitarle el foco a nadie
  async create({url}) {
    const w = await normalWindow();
    let tab;
    if (w) {
      tab = await chrome.tabs.create({windowId: w.id, url: url || 'about:blank', active: false});
    } else { // Chrome sin ventanas: una minimizada y sin foco
      const nw = await chrome.windows.create({url: url || 'about:blank', focused: false, state: 'minimized'});
      tab = nw.tabs[0];
    }
    await chrome.tabs.update(tab.id, {autoDiscardable: false}).catch(() => {});
    await putInGroup(tab).catch(() => {});
    return {targetId: String(tab.id)};
  },

  // Solo cierra pestañas del grupo de Jarvis: las de la persona nunca
  async close({tab}) {
    const t = await chrome.tabs.get(tab);
    if (!(await jarvisGroups()).has(t.groupId)) throw new Error('esa pestaña no es de Jarvis: no la cierro');
    await chrome.tabs.remove(tab);
  },

  // Pone delante esa pestaña (solo cuando la persona tiene que iniciar sesión)
  async front({tab}) {
    const t = await chrome.tabs.get(tab);
    if (t.groupId !== -1) await chrome.tabGroups.update(t.groupId, {collapsed: false}).catch(() => {});
    await chrome.tabs.update(tab, {active: true});
    await chrome.windows.update(t.windowId, {focused: true, state: 'normal'});
  },

  // Un comando de DevTools en esa pestaña
  async cdp({tab, method, params}) {
    await attach(tab);
    return await chrome.debugger.sendCommand({tabId: tab}, method, params || {});
  },

  async detach({tab}) {
    await release(tab);
  },
};

// ------------------------------------------------------------------ debugger
async function attach(tabId) {
  if (attached.has(tabId)) {
    clearTimeout(attached.get(tabId));
  } else {
    try {
      await chrome.debugger.attach({tabId}, '1.3');
    } catch (e) {
      if (!String(e.message || e).includes('Already attached')) throw e;
    }
  }
  attached.set(tabId, setTimeout(() => release(tabId), IDLE_DETACH_MS));
}

async function release(tabId) {
  clearTimeout(attached.get(tabId));
  attached.delete(tabId);
  await chrome.debugger.detach({tabId}).catch(() => {});
}

chrome.debugger.onEvent.addListener((source, method, params) => {
  if (source.tabId !== undefined && attached.has(source.tabId)) send({event: method, tab: source.tabId, params});
});
chrome.debugger.onDetach.addListener((source) => {
  clearTimeout(attached.get(source.tabId));
  attached.delete(source.tabId);
});
chrome.tabs.onRemoved.addListener((tabId) => {
  clearTimeout(attached.get(tabId));
  attached.delete(tabId);
});
