'use strict';
// Micro Remoto — app del móvil.
// Modo Directo: μ-law 16 kHz por fetch + Web Audio (poco retraso, necesita la pantalla encendida).
// Modo Pantalla apagada: MP3 en un <audio> (unos segundos de retraso, sigue sonando bloqueado).
(() => {
  const $ = (s) => document.querySelector(s);
  const store = {
    get(k, d) { try { const v = localStorage.getItem('micro.' + k); return v === null ? d : JSON.parse(v); } catch { return d; } },
    set(k, v) { try { localStorage.setItem('micro.' + k, JSON.stringify(v)); } catch { /* sin almacenamiento */ } },
  };
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const isIOS = /iPad|iPhone|iPod/.test(navigator.userAgent)
    || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  const fmtSec = (s) => s.toLocaleString('es-ES', { minimumFractionDigits: 1, maximumFractionDigits: 1 }) + ' s';

  const ui = {
    play: $('#play'), hint: $('#hint'), pill: $('#pill'), pillText: $('#pillText'), dev: $('#dev'),
    err: $('#err'), meter: $('#meter'), modeNote: $('#modeNote'), volRow: $('#volRow'), vol: $('#vol'),
    volOut: $('#volOut'), foot: $('#foot'), toast: $('#toast'), blocked: $('#blocked'), audio: $('#bgaudio'),
    seg: [...document.querySelectorAll('.seg [data-mode]')],
  };

  let mode = store.get('mode', 'live') === 'bg' ? 'bg' : 'live';
  let volume = Number(store.get('volume', 1));
  if (!(volume >= 0 && volume <= 8)) volume = 1;
  let playing = false;
  let status = null;   // último estado que manda el Mac
  let online = false;  // canal de estado conectado
  let netOk = true;    // canal de audio conectado
  let gone = false;    // el enlace se cambió desde el Mac

  const APP_VERSION = 3;

  // ------------------------------------------------------------ modo Directo
  const RATE = 16000;
  const FRAME = 640;          // 40 ms por bloque
  const BASE_TARGET = 0.25;   // colchón inicial contra los saltos de la red
  const MAX_TARGET = 2.0;
  const CATCHUP_RATE = 1.04;  // si se acumula retraso, se reproduce un 4 % más rápido hasta recuperarlo

  // Tabla G.711 μ-law → [-1, 1]
  const ULAW = new Float32Array(256);
  for (let i = 0; i < 256; i++) {
    const u = ~i & 0xff;
    const t = (((u & 0x0f) << 3) + 0x84) << ((u >> 4) & 0x07);
    ULAW[i] = (u & 0x80 ? 0x84 - t : t - 0x84) / 32768;
  }

  const live = {
    ctx: null, gain: null, gen: 0, abort: null, running: false,
    playTime: 0, target: BASE_TARGET, latency: 0, buf: null, n: 0,
    stats: { underruns: 0, skipped: 0, frames: 0, reconnects: 0 },

    start() {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return false;
      if (!this.ctx) {
        this.ctx = new AC({ latencyHint: 'interactive' });
        this.gain = this.ctx.createGain();
        const limiter = this.ctx.createDynamicsCompressor(); // evita saturar al subir el volumen
        limiter.threshold.value = -4;
        limiter.knee.value = 2;
        limiter.ratio.value = 20;
        limiter.attack.value = 0.002;
        limiter.release.value = 0.15;
        this.gain.connect(limiter);
        limiter.connect(this.ctx.destination);
        // Desbloquea el audio en iOS dentro del toque.
        const s = this.ctx.createBufferSource();
        s.buffer = this.ctx.createBuffer(1, 1, 22050);
        s.connect(this.ctx.destination);
        s.start(0);
      }
      this.ctx.resume().catch(() => {});
      this.setVolume(volume);
      this.running = true;
      this.target = BASE_TARGET;
      this.loop(++this.gen);
      return true;
    },

    stop() {
      this.running = false;
      this.gen++;
      if (this.abort) { this.abort.abort(); this.abort = null; }
      if (this.ctx && this.ctx.state === 'running') this.ctx.suspend().catch(() => {});
    },

    setVolume(v) {
      if (this.gain) this.gain.gain.setTargetAtTime(v, this.ctx.currentTime, 0.03);
    },

    // Al volver a la app (iOS suspende el audio en segundo plano).
    wake() {
      if (!this.ctx || this.ctx.state === 'running') return;
      this.ctx.resume().catch(() => {});
      setTimeout(() => {
        if (playing && mode === 'live' && this.ctx.state !== 'running') {
          stopPlayback();
          toast('Toca el botón para seguir escuchando');
        }
      }, 700);
    },

    async loop(gen) {
      let wait = 400;
      while (this.running && gen === this.gen) {
        const ac = new AbortController();
        this.abort = ac;
        try {
          const r = await fetch('ulaw-voz', { cache: 'no-store', signal: ac.signal });
          if (r.status === 404) { linkGone(); return; }
          if (!r.ok || !r.body) throw new Error('HTTP ' + r.status);
          const reader = r.body.getReader();
          this.reset();
          setNet(true);
          for (;;) {
            const { value, done } = await reader.read();
            if (done || gen !== this.gen) break;
            this.feed(value);
            wait = 400;
          }
        } catch { /* red caída: se reintenta abajo */ }
        if (!this.running || gen !== this.gen) return;
        this.stats.reconnects++;
        setNet(false);
        await sleep(wait);
        wait = Math.min(wait * 2, 5000);
      }
    },

    reset() {
      this.buf = new Float32Array(FRAME);
      this.n = 0;
      this.playTime = 0;
    },

    feed(bytes) {
      for (let i = 0; i < bytes.length; i++) {
        this.buf[this.n++] = ULAW[bytes[i]];
        if (this.n === FRAME) {
          this.schedule(this.buf);
          this.buf = new Float32Array(FRAME);
          this.n = 0;
        }
      }
    },

    schedule(data) {
      const ctx = this.ctx;
      if (!ctx || ctx.state !== 'running') { this.playTime = 0; return; }
      const now = ctx.currentTime;
      let ahead = this.playTime - now;
      this.stats.frames++;
      if (ahead < 0.01) {
        // Se vació el colchón (la red se atascó): arranca de nuevo con más margen.
        if (this.playTime) {
          this.stats.underruns++;
          this.target = Math.min(MAX_TARGET, this.target * 1.5 + 0.05);
        }
        this.playTime = now + this.target;
        ahead = this.target;
      } else if (ahead > this.target + 1.5) {
        this.stats.skipped++;
        return; // muy atrasados: salta este bloque para volver al directo
      } else {
        this.target = Math.max(BASE_TARGET, this.target - 0.0002); // va bajando si la red se porta bien
      }
      const rate = ahead > this.target + 0.12 ? CATCHUP_RATE : 1;
      const buffer = ctx.createBuffer(1, data.length, RATE);
      buffer.getChannelData(0).set(data);
      const src = ctx.createBufferSource();
      src.buffer = buffer;
      src.playbackRate.value = rate;
      src.connect(this.gain);
      src.start(this.playTime);
      this.playTime += buffer.duration / rate;
      this.latency = ahead;
    },
  };

  // ------------------------------------------------------------ modo Pantalla apagada
  const bg = {
    el: ui.audio, running: false, timer: null, ignorePause: false,

    start() {
      this.running = true;
      this.connect();
    },

    connect() {
      clearTimeout(this.timer);
      this.ignorePause = true;
      this.el.src = 'live.mp3?t=' + Date.now();
      const p = this.el.play();
      const done = () => { this.ignorePause = false; };
      if (p && p.then) {
        p.then(done, (err) => {
          done();
          if (err && err.name === 'NotAllowedError') { stopPlayback(); toast('Toca el botón para empezar'); }
        });
      } else done();
    },

    retry() {
      if (!this.running) return;
      clearTimeout(this.timer);
      setNet(false);
      this.timer = setTimeout(() => this.connect(), 1500);
    },

    stop() {
      this.running = false;
      clearTimeout(this.timer);
      this.ignorePause = true;
      this.el.pause();
      this.el.removeAttribute('src');
      this.el.load();
      this.ignorePause = false;
    },
  };
  ui.audio.addEventListener('playing', () => setNet(true));
  ui.audio.addEventListener('error', () => bg.retry());
  ui.audio.addEventListener('ended', () => bg.retry());
  ui.audio.addEventListener('stalled', () => { if (status && status.s === 'live') bg.retry(); });
  ui.audio.addEventListener('pause', () => {
    // Pausa del sistema (auriculares desconectados, control de la pantalla de bloqueo…)
    if (bg.running && !bg.ignorePause && playing && mode === 'bg') stopPlayback();
  });

  // ------------------------------------------------------------ control
  function startPlayback() {
    if (playing || gone) return;
    if (navigator.audioSession) { try { navigator.audioSession.type = 'playback'; } catch { /* iOS < 17 */ } }
    playing = true;
    netOk = true;
    if (mode === 'live') {
      if (!live.start()) {
        playing = false;
        toast('Este navegador no admite el modo Directo. Prueba «Pantalla apagada».');
        return render();
      }
      if (isIOS && !navigator.audioSession && !store.get('iosHint', false)) {
        store.set('iosHint', true);
        toast('¿No suena? Quita el modo silencio del iPhone.');
      }
    } else {
      bg.start();
    }
    setMediaSession();
    render();
  }

  function stopPlayback() {
    if (!playing) return;
    playing = false;
    live.stop();
    bg.stop();
    if ('mediaSession' in navigator) { try { navigator.mediaSession.playbackState = 'paused'; } catch { /* nada */ } }
    render();
  }

  function setMode(m) {
    if (m === mode) return;
    const was = playing;
    if (was) stopPlayback();
    mode = m;
    store.set('mode', m);
    if (was) startPlayback();
    render();
  }

  function setVolume(v) {
    volume = v;
    store.set('volume', v);
    ui.vol.value = String(v);
    ui.volOut.textContent = v === 0 ? 'Mudo' : '×' + v.toLocaleString('es-ES');
    ui.vol.style.setProperty('--fill', (v / 8) * 100 + '%');
    live.setVolume(v);
  }

  function setNet(ok) {
    if (netOk === ok) return;
    netOk = ok;
    render();
  }

  function setMediaSession() {
    if (!('mediaSession' in navigator)) return;
    try {
      navigator.mediaSession.metadata = new MediaMetadata({
        title: 'Micro del Mac',
        artist: 'Micro Remoto · en directo',
        artwork: [{ src: new URL('icon-512.png', location.href).href, sizes: '512x512', type: 'image/png' }],
      });
      navigator.mediaSession.playbackState = 'playing';
      navigator.mediaSession.setActionHandler('play', () => startPlayback());
      navigator.mediaSession.setActionHandler('pause', () => stopPlayback());
      navigator.mediaSession.setActionHandler('stop', () => stopPlayback());
    } catch { /* no soportado */ }
  }

  let toastTimer = null;
  function toast(text) {
    ui.toast.textContent = text;
    ui.toast.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => ui.toast.classList.remove('show'), 3800);
  }

  function linkGone() {
    gone = true;
    stopPlayback();
    if (es) es.close();
    ui.blocked.hidden = false;
  }

  // ------------------------------------------------------------ estado del Mac
  let es = null;
  function connectStatus() {
    if (gone) return;
    es = new EventSource('status');
    es.onmessage = (e) => {
      try { status = JSON.parse(e.data); } catch { return; }
      online = true;
      if (status.v && status.v !== APP_VERSION) return reloadForUpdate();
      onLevel(status.lvl || 0);
      render();
    };
    es.onerror = () => {
      online = false;
      render();
      if (es.readyState === EventSource.CLOSED) { es.close(); setTimeout(checkLink, 2000); }
    };
  }
  // El Mac se actualizó: recarga para usar la versión nueva (como mucho una vez por minuto).
  function reloadForUpdate() {
    let last = 0;
    try { last = Number(sessionStorage.getItem('micro.reloadAt')) || 0; } catch { /* nada */ }
    if (Date.now() - last < 60000) return;
    try { sessionStorage.setItem('micro.reloadAt', String(Date.now())); } catch { /* nada */ }
    location.reload();
  }

  async function checkLink() {
    try {
      const r = await fetch('status', { method: 'HEAD', cache: 'no-store' });
      if (r.status === 404) return linkGone();
    } catch { /* el Mac no responde: se reintenta */ }
    connectStatus();
  }

  // ------------------------------------------------------------ nivel
  const HIST = 36;
  const hist = new Array(HIST).fill(0);
  let lvlTarget = 0;
  let lvlShown = 0;

  function onLevel(l) {
    lvlTarget = l;
    hist.push(l);
    hist.shift();
    drawMeter();
  }

  function drawMeter() {
    const c = ui.meter;
    const dpr = Math.min(window.devicePixelRatio || 1, 3);
    const w = c.clientWidth;
    const h = c.clientHeight;
    if (!w || !h) return;
    if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)) {
      c.width = Math.round(w * dpr);
      c.height = Math.round(h * dpr);
    }
    const g = c.getContext('2d');
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, w, h);
    const gap = 3;
    const bw = (w - gap * (HIST - 1)) / HIST;
    const active = playing && status && status.s === 'live';
    g.fillStyle = active ? '#ff5a36' : '#3a414c';
    for (let i = 0; i < HIST; i++) {
      const v = active ? hist[i] : 0;
      const bh = Math.max(3, v * h);
      const x = i * (bw + gap);
      const y = (h - bh) / 2;
      g.globalAlpha = active ? 0.3 + 0.7 * (i / (HIST - 1)) : 1;
      if (g.roundRect) { g.beginPath(); g.roundRect(x, y, bw, bh, Math.min(bw / 2, 2)); g.fill(); } else g.fillRect(x, y, bw, bh);
    }
    g.globalAlpha = 1;
  }

  function tick() {
    const t = playing ? lvlTarget : 0;
    lvlShown += (t - lvlShown) * 0.25;
    if (Math.abs(t - lvlShown) < 0.002) lvlShown = t;
    ui.play.style.setProperty('--lvl', lvlShown.toFixed(3));
    requestAnimationFrame(tick);
  }

  // ------------------------------------------------------------ pintar
  const MODE_NOTES = {
    live: 'Casi sin retraso. Mantén esta pantalla abierta y encendida.',
    bg: 'Sigue sonando con el móvil bloqueado o en otra app. Va con unos segundos de retraso.',
  };

  function render() {
    const s = status && status.s;
    ui.play.setAttribute('aria-pressed', String(playing));
    ui.play.setAttribute('aria-label', playing ? 'Dejar de escuchar' : 'Escuchar');

    let tone = 'off';
    let text = 'Conectando…';
    if (!online) { text = status ? 'Sin conexión' : 'Conectando…'; }
    else if (s === 'paused') { tone = 'warn'; text = 'Pausado en el Mac'; }
    else if (s === 'error') { tone = 'err'; text = 'Error del micro'; }
    else if (s === 'live') { tone = 'live'; text = 'En directo'; }
    else if (s === 'starting') { tone = 'ok'; text = 'Encendiendo…'; }
    else { tone = 'ok'; text = 'Listo'; }
    ui.pill.dataset.tone = tone;
    ui.pillText.textContent = text;

    let hint = 'Toca para escuchar';
    if (playing) {
      if (!online || !netOk) hint = 'Reconectando…';
      else if (s === 'paused') hint = 'El micro está en pausa en el Mac';
      else if (s === 'error') hint = 'El Mac no puede usar el micro';
      else if (s !== 'live') hint = 'Encendiendo el micro…';
      else if (mode === 'live') {
        hint = 'Escuchando · retraso ≈ ' + fmtSec(Math.max(0.1, live.latency + 0.08));
        if (live.target > 0.8) hint += ' · red lenta';
      }
      else hint = 'Escuchando · también con la pantalla apagada';
    }
    ui.hint.textContent = hint;
    ui.err.textContent = s === 'error' && status.err ? status.err : '';

    ui.dev.textContent = status && status.dev ? 'Micro: ' + (status.dev === 'default' ? 'el predeterminado' : status.dev) : 'Micrófono del Mac';
    ui.foot.textContent = online && status
      ? status.n + (status.n === 1 ? ' persona escuchando' : ' personas escuchando')
      : ' ';

    for (const b of ui.seg) b.setAttribute('aria-checked', String(b.dataset.mode === mode));
    ui.modeNote.textContent = MODE_NOTES[mode];
    ui.volRow.hidden = mode !== 'live';
    if (!playing) drawMeter();
  }

  // ------------------------------------------------------------ eventos
  ui.play.addEventListener('click', () => (playing ? stopPlayback() : startPlayback()));
  for (const b of ui.seg) b.addEventListener('click', () => setMode(b.dataset.mode));
  ui.vol.addEventListener('input', () => setVolume(Number(ui.vol.value)));
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && playing && mode === 'live') live.wake();
  });
  window.addEventListener('resize', drawMeter);

  // Para diagnosticar desde la consola: microDebug()
  window.microDebug = () => ({ ...live.stats, target: live.target, latency: live.latency, ctx: live.ctx && live.ctx.state });

  setVolume(volume);
  render();
  connectStatus();
  requestAnimationFrame(tick);
})();
