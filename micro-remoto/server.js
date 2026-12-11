#!/usr/bin/env node
// Micro Remoto — escucha desde el móvil lo que capta el micrófono del Mac.
// Sin dependencias: solo Node 18+, ffmpeg (brew install ffmpeg) y las herramientas de Xcode
// (compila el capturador nativo mic-capture.swift la primera vez).
'use strict';

const http = require('http');
const fs = require('fs');
const path = require('path');
const os = require('os');
const crypto = require('crypto');
const { spawn, execFile, execFileSync } = require('child_process');

const PORT = Number(process.env.PORT) || 8765;
const ROOT = __dirname;
const PUB = path.join(ROOT, 'public');
const CONFIG_FILE = path.join(ROOT, 'config.json');

const APP_VERSION = 3;                      // si cambia, los móviles recargan la app solos
const PCM_RATE = 16000;                     // modo Directo: μ-law 8 bit mono a 16 kHz (128 kbps), muy poco retraso
const MP3_RATE = 44100;                     // modo Pantalla apagada: MP3 que el móvil reproduce en segundo plano
const MP3_KBPS = 64;
const IDLE_STOP_MS = 4000;                  // el micro se apaga 4 s después de que se vaya el último oyente
const MAX_BACKLOG_PCM = PCM_RATE * 3;       // 3 s de audio atascado en un cliente lento → se descarta
const MAX_BACKLOG_MP3 = MP3_KBPS * 125 * 4; // 4 s
const MAX_GAIN_DB = 40;
// Quita el zumbido eléctrico de la red (50 Hz y sus armónicos hasta 2 kHz, con filtros estrechos
// que no tocan la voz) y los graves sordos.
const MAINS_HZ = Number(process.env.MAINS_HZ) || 50; // 60 en América
const HUM_FILTER = [
  'highpass=f=90', 'highpass=f=90',
  ...Array.from({ length: Math.floor(2000 / MAINS_HZ) }, (_, i) =>
    `bandreject=f=${MAINS_HZ * (i + 1)}:width_type=h:width=${i < 4 ? 4 : 6}`),
].join(',');
const DENOISE = 'afftdn=nr=18:nf=-60:tn=1'; // parte del soplido de fondo
// «Solo voz» (para escuchar): deja la banda de la voz (200 Hz–4 kHz), quita mucho más soplido y una puerta
// silencia lo que queda cuando nadie habla. Va antes de amplificar, así no depende de la ganancia.
// Medido con el micro real: el ruido en silencio baja de −41 a unos −80 dB y una voz débil pasa entera.
const VOICE_FILTER = 'highpass=f=200,highpass=f=200,lowpass=f=4000,lowpass=f=4000,'
  + 'afftdn=nr=30:nf=-60:tn=1,agate=threshold=0.0008:ratio=20:range=0.01:attack=5:release=300:makeup=1';

// Tabla G.711 μ-law → lineal (para medir el nivel).
const ULAW = new Int16Array(256);
for (let i = 0; i < 256; i++) {
  const u = ~i & 0xff;
  const t = (((u & 0x0f) << 3) + 0x84) << ((u >> 4) & 0x07);
  ULAW[i] = u & 0x80 ? 0x84 - t : t - 0x84;
}

const HELPER_SRC = path.join(ROOT, 'mic-capture.swift');
const HELPER = path.join(ROOT, 'bin', 'mic-capture');
const CAPTURE_RATE = 48000;
let useHelper = false; // true si el capturador nativo está compilado

const FFMPEG = process.env.FFMPEG
  || ['/opt/homebrew/bin/ffmpeg', '/usr/local/bin/ffmpeg'].find((p) => fs.existsSync(p))
  || 'ffmpeg';

const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const newToken = () => crypto.randomBytes(16).toString('base64url');
const stamp = () => new Date().toLocaleTimeString('es-ES', { hour12: false });

// ---------------------------------------------------------------- configuración
const cfg = (() => {
  let c = {};
  try { c = JSON.parse(fs.readFileSync(CONFIG_FILE, 'utf8')); } catch { /* primera vez */ }
  return {
    token: typeof c.token === 'string' && /^[\w-]{16,}$/.test(c.token) ? c.token : newToken(),
    device: typeof c.device === 'string' && c.device ? c.device : null, // null = automático
    gainDb: Number.isFinite(c.gainDb) ? clamp(c.gainDb, 0, MAX_GAIN_DB) : 0,
    clean: c.clean !== false, // filtro anti-zumbido activado por defecto
    voiceOnly: c.voiceOnly !== false, // «solo voz» para escuchar, activado por defecto
  };
})();
function saveConfig() {
  fs.writeFileSync(CONFIG_FILE, JSON.stringify(cfg, null, 2) + '\n', { mode: 0o600 });
}
saveConfig();

// ---------------------------------------------------------------- capturador nativo
// La entrada avfoundation de ffmpeg descarta paquetes de audio en macOS (cortes y chasquidos),
// así que el micro se lee con un pequeño programa CoreAudio y ffmpeg solo filtra y codifica.
function buildHelper() {
  return new Promise((resolve) => {
    let srcTime = 0;
    let binTime = 0;
    try { srcTime = fs.statSync(HELPER_SRC).mtimeMs; } catch { /* sin fuente */ }
    try { binTime = fs.statSync(HELPER).mtimeMs; } catch { /* sin compilar */ }
    if (binTime && binTime >= srcTime) return resolve(true);
    if (!srcTime) return resolve(false);
    console.log('  Preparando el capturador de audio (solo la primera vez)…');
    fs.mkdirSync(path.dirname(HELPER), { recursive: true });
    execFile('xcrun', ['swiftc', '-O', '-swift-version', '5', HELPER_SRC, '-o', HELPER], { timeout: 300000 },
      (err, _out, stderr) => {
        if (!err) return resolve(true);
        console.error('  No pude compilar el capturador nativo; uso ffmpeg directamente (puede haber cortes).');
        console.error('  ' + String(stderr || err.message).trim().split('\n').pop());
        resolve(false);
      });
  });
}

// ---------------------------------------------------------------- micrófonos
let devices = [];
let systemDefault = null;
function listDevices() {
  if (useHelper) {
    return new Promise((resolve) => {
      execFile(HELPER, ['--list'], { timeout: 10000 }, (_err, out) => {
        try {
          const list = JSON.parse(String(out));
          devices = list.map((d) => d.name);
          systemDefault = (list.find((d) => d.default) || {}).name || null;
        } catch { /* se queda la lista anterior */ }
        resolve(devices);
      });
    });
  }
  return new Promise((resolve) => {
    execFile(FFMPEG, ['-hide_banner', '-f', 'avfoundation', '-list_devices', 'true', '-i', ''],
      { timeout: 10000 }, (_err, _out, stderr) => {
        const names = [];
        let inAudio = false;
        for (const line of String(stderr || '').split('\n')) {
          if (/audio devices:/i.test(line)) { inAudio = true; continue; }
          if (/video devices:/i.test(line)) { inAudio = false; continue; }
          const m = inAudio && line.match(/\]\s+\[(\d+)\]\s+(.+?)\s*$/);
          if (m) names.push(m[2]);
        }
        if (names.length) devices = names;
        resolve(devices);
      });
  });
}
function autoDevice() {
  return devices.find((n) => /built-in (microphone|input)|micr[oó]fono|microphone/i.test(n) && !/line/i.test(n))
    || systemDefault || 'default';
}
function currentDevice() {
  if (cfg.device && (cfg.device === 'default' || devices.includes(cfg.device))) return cfg.device;
  return autoDevice();
}

// ---------------------------------------------------------------- captura
const pcmSubs = new Set();    // oyentes en modo Directo
const mp3Subs = new Set();    // oyentes en modo Pantalla apagada
const detSubs = new Set();    // el vigilante de Jarvis: todo lo que se oye, sin la puerta de «solo voz»
const statusSubs = new Set(); // móviles con la app abierta (no encienden el micro)
const monitors = new Set();   // panel del Mac visible (enciende el micro para ver el nivel)
const panelViewers = new Set(); // panel del Mac en segundo plano (no enciende el micro)

const cap = {
  proc: null, caff: null, device: null,
  state: 'idle', // idle | starting | live | error
  error: null, paused: false, failures: 0,
  level: 0, peak: 0,
  stopTimer: null, retryTimer: null,
};

const listenerCount = () => pcmSubs.size + mp3Subs.size + detSubs.size;
const wanted = () => !cap.paused && listenerCount() + monitors.size > 0;

function reconcile() {
  if (wanted()) {
    clearTimeout(cap.stopTimer); cap.stopTimer = null;
    if (!cap.proc && !cap.retryTimer) startCapture();
  } else {
    if (cap.retryTimer) { clearTimeout(cap.retryTimer); cap.retryTimer = null; cap.state = 'idle'; }
    if (cap.proc && !cap.stopTimer) {
      cap.stopTimer = setTimeout(() => {
        cap.stopTimer = null;
        if (!wanted()) stopCapture();
      }, cap.paused ? 0 : IDLE_STOP_MS);
    }
  }
  broadcastStatus();
}

function startCapture() {
  const dev = currentDevice();
  const head = [];
  let input;
  if (useHelper) {
    input = ['-fflags', 'nobuffer', '-f', 'f32le', '-ar', String(CAPTURE_RATE), '-ac', '1', '-i', 'pipe:0'];
  } else {
    input = ['-nostdin', '-f', 'avfoundation', '-i', `:${dev}`];
    head.push('aresample=async=1000:first_pts=0'); // rellena los paquetes que pierde avfoundation
  }
  if (cfg.clean) head.push(HUM_FILTER);
  const gain = cfg.gainDb > 0 ? `,volume=${cfg.gainDb}dB,alimiter=limit=0.9:level=0` : '';
  const listen = cfg.voiceOnly ? VOICE_FILTER : cfg.clean ? DENOISE : 'anull';
  const detect = cfg.clean ? DENOISE : 'anull';
  // [p] Directo y [m] MP3: lo que escuchas en el móvil · [d] el vigilante de Jarvis (sin la puerta de «solo voz»)
  const graph = `[0:a]${head.length ? head.join(',') + ',' : ''}asplit=2[e][v];`
    + `[e]${listen}${gain},asplit=2[p][m];[v]${detect}${gain}[d]`;
  const args = [
    '-hide_banner', '-loglevel', 'error',
    ...input,
    '-filter_complex', graph,
    '-map', '[p]', '-ac', '1', '-ar', String(PCM_RATE), '-c:a', 'pcm_mulaw', '-f', 'mulaw', '-flush_packets', '1', 'pipe:1',
    '-map', '[m]', '-ac', '1', '-ar', String(MP3_RATE), '-c:a', 'libmp3lame', '-b:a', `${MP3_KBPS}k`,
    '-f', 'mp3', '-flush_packets', '1', 'pipe:3',
    '-map', '[d]', '-ac', '1', '-ar', String(PCM_RATE), '-c:a', 'pcm_mulaw', '-f', 'mulaw', '-flush_packets', '1', 'pipe:4',
  ];
  const proc = spawn(FFMPEG, args, { stdio: [useHelper ? 'pipe' : 'ignore', 'pipe', 'pipe', 'pipe', 'pipe'] });
  cap.proc = proc;
  cap.device = dev;
  cap.state = 'starting';
  cap.error = null;
  console.log(`[${stamp()}] micro encendido (${dev})`);

  let errTail = '';
  if (useHelper) {
    const mic = spawn(HELPER, [...(dev === 'default' ? [] : ['--device', dev]), '--rate', String(CAPTURE_RATE)],
      { stdio: ['ignore', 'pipe', 'pipe'] });
    proc.mic = mic;
    mic.stdout.pipe(proc.stdin);
    proc.stdin.on('error', () => { /* ffmpeg ya cerró */ });
    mic.stderr.on('data', (d) => { errTail = (errTail + d).slice(-500); });
    mic.on('error', (e) => { errTail = e.message; });
    mic.on('close', () => { if (!proc.intentional) proc.stdin.end(); }); // ffmpeg termina y se reintenta
  }
  // Ignora los trozos rezagados de un ffmpeg que ya se mandó cerrar.
  proc.stdout.on('data', (c) => { if (cap.proc === proc) onPcm(c); });
  proc.stdio[3].on('data', (c) => { if (cap.proc === proc) onMp3(c); });
  proc.stdio[4].on('data', (c) => { if (cap.proc === proc) for (const sub of detSubs) send(sub, c, MAX_BACKLOG_PCM); });
  proc.stderr.on('data', (d) => { errTail = (errTail + d).slice(-500); });
  proc.on('error', (e) => {
    errTail = e.code === 'ENOENT' ? 'No encuentro ffmpeg. Instálalo con: brew install ffmpeg' : e.message;
  });
  proc.on('close', (code) => {
    if (proc.mic) proc.mic.kill('SIGTERM');
    if (proc.intentional) return;
    if (cap.proc === proc) cap.proc = null;
    stopCaffeinate();
    cap.level = 0;
    cap.failures += 1;
    cap.state = 'error';
    cap.error = errTail.trim().split('\n').pop() || `ffmpeg se cerró (código ${code})`;
    console.error(`[${stamp()}] el micro falló: ${cap.error}`);
    cap.retryTimer = setTimeout(() => { cap.retryTimer = null; reconcile(); },
      Math.min(10000, 1000 * cap.failures));
    broadcastStatus();
  });
  startCaffeinate();
}

function stopCapture() {
  const proc = cap.proc;
  if (!proc) return;
  proc.intentional = true;
  if (proc.mic) proc.mic.kill('SIGTERM');
  proc.kill('SIGTERM');
  cap.proc = null;
  cap.state = 'idle';
  cap.level = 0;
  stopCaffeinate();
  console.log(`[${stamp()}] micro apagado`);
}

function restartCapture() {
  clearTimeout(cap.retryTimer); cap.retryTimer = null;
  cap.failures = 0;
  if (cap.proc) stopCapture();
  reconcile();
}

function onPcm(chunk) {
  if (cap.state !== 'live') { cap.state = 'live'; cap.failures = 0; broadcastStatus(); }
  const n = chunk.length; // 1 byte por muestra
  if (!n) return;
  let sum = 0;
  for (let i = 0; i < n; i++) { const v = ULAW[chunk[i]] / 32768; sum += v * v; }
  const db = 20 * Math.log10(Math.sqrt(sum / n) + 1e-9);
  cap.peak = Math.max(cap.peak, clamp((db + 60) / 54, 0, 1));
  for (const sub of pcmSubs) send(sub, chunk, MAX_BACKLOG_PCM);
}

function onMp3(chunk) {
  for (const sub of mp3Subs) send(sub, chunk, MAX_BACKLOG_MP3);
}

function send(sub, chunk, maxBacklog) {
  if (sub.res.writableLength > maxBacklog) { sub.dropped += chunk.length; return; }
  sub.res.write(chunk);
}

// Evita que el Mac se duerma mientras alguien escucha.
function startCaffeinate() {
  if (cap.caff || process.platform !== 'darwin') return;
  const c = spawn('caffeinate', ['-i', '-w', String(process.pid)], { stdio: 'ignore' });
  c.on('error', () => {});
  c.on('exit', () => { if (cap.caff === c) cap.caff = null; });
  cap.caff = c;
}
function stopCaffeinate() {
  if (cap.caff) { cap.caff.kill(); cap.caff = null; }
}

// ---------------------------------------------------------------- estado en vivo (SSE)
function publicStatus() {
  return {
    v: APP_VERSION,
    s: cap.paused ? 'paused' : cap.state,
    lvl: Math.round(cap.level * 100) / 100,
    n: listenerCount(),
    dev: cap.device || currentDevice(),
    err: !cap.paused && cap.state === 'error' ? cap.error : undefined,
  };
}
function panelStatus() {
  return {
    ...publicStatus(),
    paused: cap.paused,
    listeners: [...pcmSubs, ...mp3Subs, ...detSubs].map((s) => ({ ip: s.ip, mode: s.mode, since: s.since })),
  };
}
function broadcastStatus() {
  if (statusSubs.size) {
    const msg = `data: ${JSON.stringify(publicStatus())}\n\n`;
    for (const res of statusSubs) res.write(msg);
  }
  if (monitors.size || panelViewers.size) {
    const msg = `data: ${JSON.stringify(panelStatus())}\n\n`;
    for (const res of monitors) res.write(msg);
    for (const res of panelViewers) res.write(msg);
  }
}
setInterval(() => {
  cap.level = cap.state === 'live' ? Math.max(cap.peak, cap.level * 0.6) : 0;
  cap.peak = 0;
  broadcastStatus();
}, 100);

// ---------------------------------------------------------------- HTTP
const TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
};
const APP_CSP = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
  + "media-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'";
const PANEL_CSP = "default-src 'self'; script-src 'self' https://cdnjs.cloudflare.com; style-src 'self' 'unsafe-inline'; "
  + "img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'";

function baseHeaders(extra) {
  return { 'Referrer-Policy': 'no-referrer', 'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'no-cache', ...extra };
}
function sendFile(res, file, extra = {}) {
  fs.readFile(path.join(PUB, file), (err, buf) => {
    if (err) return notFound(res);
    res.writeHead(200, baseHeaders({ 'Content-Type': TYPES[path.extname(file)] || 'application/octet-stream', ...extra }));
    res.end(buf);
  });
}
function sendJson(res, obj, code = 200) {
  res.writeHead(code, baseHeaders({ 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' }));
  res.end(JSON.stringify(obj));
}
function sendText(res, code, text) {
  res.writeHead(code, baseHeaders({ 'Content-Type': 'text/plain; charset=utf-8' }));
  res.end(text + '\n');
}
const notFound = (res) => sendText(res, 404, 'No encontrado');

function clientIp(req) {
  return String(req.socket.remoteAddress || '').replace(/^::ffff:/, '');
}

function tokenOk(candidate) {
  const a = Buffer.from(String(candidate));
  const b = Buffer.from(cfg.token);
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}

// El panel solo responde a este Mac, y solo con Host localhost (evita DNS rebinding).
function isLocal(req) {
  const addr = clientIp(req);
  const host = String(req.headers.host || '').replace(/:\d+$/, '').toLowerCase();
  return (addr === '127.0.0.1' || addr === '::1') && ['localhost', '127.0.0.1', '[::1]'].includes(host);
}
function postAllowed(req) {
  const ct = String(req.headers['content-type'] || '');
  const origin = req.headers.origin;
  return ct.startsWith('application/json')
    && (!origin || /^http:\/\/(localhost|127\.0\.0\.1|\[::1\]):\d+$/.test(origin));
}
function readJson(req) {
  return new Promise((resolve, reject) => {
    let body = '';
    req.setEncoding('utf8');
    req.on('data', (d) => { body += d; if (body.length > 10000) { reject(new Error('demasiado grande')); req.destroy(); } });
    req.on('end', () => { try { resolve(body ? JSON.parse(body) : {}); } catch (e) { reject(e); } });
    req.on('error', reject);
  });
}

function openAudio(req, res, set, type, mode) {
  res.writeHead(200, baseHeaders({
    'Content-Type': type,
    'Cache-Control': 'no-store, no-transform',
    'Connection': 'keep-alive',
    'X-Accel-Buffering': 'no',
  }));
  if (req.method === 'HEAD') return res.end();
  res.socket.setNoDelay(true);
  const sub = { res, ip: clientIp(req), mode, since: Date.now(), dropped: 0 };
  set.add(sub);
  console.log(`[${stamp()}] + ${sub.ip} escucha (${mode}) · ${listenerCount()} en total`);
  res.on('close', () => {
    if (!set.delete(sub)) return;
    const lost = sub.dropped ? ` · se perdieron ${(sub.dropped / (mode === 'pantalla apagada' ? MP3_KBPS * 125 : PCM_RATE)).toFixed(1)} s por red lenta` : '';
    console.log(`[${stamp()}] - ${sub.ip} dejó de escuchar${lost} · ${listenerCount()} en total`);
    reconcile();
  });
  reconcile();
}

function openSse(req, res, set, payload) {
  res.writeHead(200, baseHeaders({
    'Content-Type': 'text/event-stream; charset=utf-8',
    'Cache-Control': 'no-store, no-transform',
    'Connection': 'keep-alive',
    'X-Accel-Buffering': 'no',
  }));
  if (req.method === 'HEAD') return res.end();
  res.socket.setNoDelay(true);
  res.write(`retry: 2000\ndata: ${JSON.stringify(payload())}\n\n`);
  set.add(res);
  res.on('close', () => { set.delete(res); reconcile(); });
  reconcile();
}

// Solo se publica cifrado por Tailscale (tailscale serve --https=8447): nada en la Wi-Fi.
const TS_PORT = Number(process.env.TS_PORT) || 8447;
const TS_HOST = (() => {
  for (const exe of ['/usr/local/bin/tailscale', '/Applications/Tailscale.app/Contents/MacOS/Tailscale']) {
    try { return JSON.parse(execFileSync(exe, ['status', '--json'], { encoding: 'utf8' })).Self.DNSName.replace(/\.$/, ''); } catch {}
  }
  return '';
})();
function phoneLinks() {
  return TS_HOST ? [{ kind: 'tailscale', label: 'Tailscale (cifrado)', url: `https://${TS_HOST}:${TS_PORT}/l/${cfg.token}/` }] : [];
}
const LOCAL_HOSTNAME = (() => {
  try { return execFileSync('/usr/sbin/scutil', ['--get', 'LocalHostName'], { encoding: 'utf8' }).trim(); } catch { return ''; }
})();

function panelState() {
  return {
    port: PORT,
    links: phoneLinks(),
    devices,
    device: cfg.device,
    activeDevice: currentDevice(),
    autoDevice: autoDevice(),
    gainDb: cfg.gainDb,
    maxGainDb: MAX_GAIN_DB,
    clean: cfg.clean,
    voiceOnly: cfg.voiceOnly,
    paused: cap.paused,
  };
}

function manifest() {
  return JSON.stringify({
    name: 'Micro Remoto',
    short_name: 'Micro',
    description: 'Escucha en directo el micrófono del Mac.',
    start_url: './',
    scope: './',
    display: 'standalone',
    orientation: 'portrait',
    background_color: '#0b0d10',
    theme_color: '#0b0d10',
    icons: [
      { src: 'icon-192.png', sizes: '192x192', type: 'image/png' },
      { src: 'icon-512.png', sizes: '512x512', type: 'image/png' },
      { src: 'icon.svg', sizes: 'any', type: 'image/svg+xml' },
    ],
  });
}

const server = http.createServer(async (req, res) => {
  let url;
  try { url = new URL(req.url, 'http://localhost'); } catch { return notFound(res); }
  const p = url.pathname;
  const isGet = req.method === 'GET' || req.method === 'HEAD';

  // ---- App del móvil: /l/<clave>/...
  const m = p.match(/^\/l\/([^/]+)(\/.*)?$/);
  if (m) {
    if (!tokenOk(m[1]) || !isGet) {
      console.log(`[${stamp()}] ${clientIp(req)} usó un enlace con la clave incorrecta`);
      return notFound(res);
    }
    const sub = m[2];
    if (sub === '/') console.log(`[${stamp()}] ${clientIp(req)} abrió la app`);
    if (!sub) { res.writeHead(302, { Location: `/l/${cfg.token}/` }); return res.end(); }
    switch (sub) {
      case '/': return sendFile(res, 'app.html', { 'Content-Security-Policy': APP_CSP });
      case '/app.js': return sendFile(res, 'app.js');
      case '/manifest.webmanifest':
        res.writeHead(200, baseHeaders({ 'Content-Type': 'application/manifest+json' }));
        return res.end(manifest());
      case '/icon.svg': case '/icon-192.png': case '/icon-512.png': case '/apple-touch-icon.png':
        return sendFile(res, sub.slice(1), { 'Cache-Control': 'max-age=86400' });
      // /ulaw-voz: la app del móvil («solo voz» si está activado) · /ulaw: todo lo que se oye, para el vigilante
      case '/ulaw-voz': return openAudio(req, res, pcmSubs, 'application/octet-stream', 'directo');
      case '/ulaw': return openAudio(req, res, detSubs, 'application/octet-stream', 'vigilante de Jarvis');
      case '/pcm': // formato antiguo: la app vieja reintenta en silencio hasta que recarga
        res.writeHead(503, baseHeaders({ 'Retry-After': '5' }));
        return res.end();
      case '/live.mp3': return openAudio(req, res, mp3Subs, 'audio/mpeg', 'pantalla apagada');
      case '/status': return openSse(req, res, statusSubs, publicStatus);
      default: return notFound(res);
    }
  }

  // ---- Panel de control: solo desde este Mac
  if (isLocal(req)) {
    if (isGet) {
      if (p === '/') return sendFile(res, 'panel.html', { 'Content-Security-Policy': PANEL_CSP });
      if (p === '/panel.js') return sendFile(res, 'panel.js');
      if (p === '/icon.svg') return sendFile(res, 'icon.svg');
      if (p === '/api/state') { await listDevices(); return sendJson(res, panelState()); }
      if (p === '/api/events') {
        const watch = url.searchParams.get('monitor') !== '0';
        return openSse(req, res, watch ? monitors : panelViewers, panelStatus);
      }
      return notFound(res);
    }
    if (req.method === 'POST') {
      if (!postAllowed(req)) return sendJson(res, { error: 'Petición no permitida' }, 403);
      let body;
      try { body = await readJson(req); } catch { return sendJson(res, { error: 'JSON no válido' }, 400); }

      if (p === '/api/config') {
        let restart = false;
        if ('device' in body) {
          const d = body.device;
          if (d === null || d === '' || d === 'auto') cfg.device = null;
          else if (d === 'default' || devices.includes(d)) cfg.device = d;
          else return sendJson(res, { error: 'Ese micrófono no existe' }, 400);
          restart = true;
        }
        if ('gainDb' in body) {
          const g = Number(body.gainDb);
          if (!Number.isFinite(g)) return sendJson(res, { error: 'Ganancia no válida' }, 400);
          cfg.gainDb = clamp(Math.round(g), 0, MAX_GAIN_DB);
          restart = true;
        }
        if ('voiceOnly' in body) {
          cfg.voiceOnly = Boolean(body.voiceOnly);
          restart = true;
        }
        if ('clean' in body) {
          cfg.clean = Boolean(body.clean);
          restart = true;
        }
        if ('paused' in body) {
          cap.paused = Boolean(body.paused);
          console.log(`[${stamp()}] micro ${cap.paused ? 'pausado' : 'reanudado'} desde el panel`);
        }
        if (restart) { saveConfig(); restartCapture(); } else reconcile();
        return sendJson(res, panelState());
      }

      if (p === '/api/new-link') {
        cfg.token = newToken();
        saveConfig();
        for (const s of [...pcmSubs, ...mp3Subs, ...detSubs]) s.res.destroy();
        for (const r of statusSubs) r.destroy();
        console.log(`[${stamp()}] enlace cambiado: los enlaces anteriores ya no funcionan`);
        return sendJson(res, panelState());
      }
      return notFound(res);
    }
    return notFound(res);
  }

  if (isGet && p === '/') {
    return sendText(res, 403, 'Micro Remoto: abre el enlace completo (escanea el código QR del panel en el Mac).');
  }
  return notFound(res);
});

// Anota cada aparato que llega desde la red (una vez por minuto), para saber si el móvil alcanza el Mac.
const lastSeen = new Map();
server.on('connection', (sock) => {
  const ip = String(sock.remoteAddress || '').replace(/^::ffff:/, '');
  if (ip === '127.0.0.1' || ip === '::1') return;
  const now = Date.now();
  if (now - (lastSeen.get(ip) || 0) > 60000) console.log(`[${stamp()}] conexión desde ${ip}`);
  lastSeen.set(ip, now);
});

server.on('error', (e) => {
  if (e.code === 'EADDRINUSE') {
    console.error(`\nEl puerto ${PORT} ya está en uso. ¿Micro Remoto ya está abierto en otra ventana?`);
    console.error(`Ciérralo, o usa otro puerto:  PORT=${PORT + 1} node server.js\n`);
    process.exit(1);
  }
  throw e;
});

function shutdown() {
  stopCapture();
  stopCaffeinate();
  console.log('\nMicro Remoto cerrado.');
  process.exit(0);
}
process.on('SIGINT', shutdown);
process.on('SIGTERM', shutdown);

buildHelper().then((ok) => { useHelper = ok; return listDevices(); }).finally(() => {
  server.listen(PORT, '127.0.0.1', () => {   // solo este Mac; al móvil llega por tailscale serve
    const panel = `http://localhost:${PORT}/`;
    const links = phoneLinks();
    console.log('\n  Micro Remoto en marcha\n');
    console.log(`  Panel (en este Mac):  ${panel}`);
    for (const l of links) console.log(`  Móvil · ${l.label.padEnd(24)} ${l.url}`);
    console.log(`\n  Micrófono: ${currentDevice()}${devices.length ? '' : '  (no pude listar los micrófonos)'}`
      + ` · captura ${useHelper ? 'nativa (CoreAudio)' : 'con ffmpeg'}`);
    console.log('  El micro solo se enciende mientras alguien escucha. Ctrl+C para cerrar.\n');
    if (process.argv.includes('--open')) spawn('open', [panel], { stdio: 'ignore' }).on('error', () => {});
  });
});
