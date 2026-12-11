'use strict';
// Micro Remoto — panel de control (solo accesible desde este Mac).
(() => {
  const $ = (s) => document.querySelector(s);
  const ui = {
    pill: $('#pill'), pillText: $('#pillText'), tabs: $('#tabs'), qr: $('#qr'), url: $('#url'), copy: $('#copy'),
    meter: $('#meter'), device: $('#device'), gain: $('#gain'), gainOut: $('#gainOut'), pause: $('#pause'),
    pauseNote: $('#pauseNote'), clean: $('#clean'), voiceOnly: $('#voiceOnly'), err: $('#err'), listeners: $('#listeners'), newLink: $('#newLink'),
  };

  let state = null;   // configuración (GET /api/state)
  let live = null;    // estado en vivo (SSE)
  let kind = null;    // enlace elegido: lan | bonjour | tailscale
  let qr = null;
  let lastQrText = '';
  let lastListeners = '';
  let tempErr = '';

  async function load() {
    const r = await fetch('/api/state', { cache: 'no-store' });
    state = await r.json();
    renderState();
  }

  async function post(path, body) {
    const r = await fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {}),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || 'No se pudo guardar');
    state = j;
    renderState();
  }

  function currentLink() {
    if (!state || !state.links.length) return null;
    return state.links.find((l) => l.kind === kind) || state.links[0];
  }

  function renderState() {
    if (!state) return;
    const link = currentLink();
    kind = link ? link.kind : null;

    ui.tabs.replaceChildren(...state.links.map((l) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.role = 'tab';
      b.textContent = l.label;
      b.setAttribute('aria-selected', String(l.kind === kind));
      b.addEventListener('click', () => { kind = l.kind; renderState(); });
      return b;
    }));

    const text = link ? link.url : '';
    ui.url.textContent = text || 'No encuentro ninguna red. ¿Está conectada la Wi-Fi?';
    ui.url.title = text;
    if (text !== lastQrText) {
      lastQrText = text;
      ui.qr.replaceChildren();
      qr = null;
      if (text && window.QRCode) {
        qr = new window.QRCode(ui.qr, {
          text, width: 464, height: 464, colorDark: '#0b0d10', colorLight: '#ffffff',
          correctLevel: window.QRCode.CorrectLevel.M,
        });
      } else if (text) {
        const p = document.createElement('p');
        p.className = 'qr-fallback';
        p.textContent = 'Sin internet no puedo dibujar el QR. Escribe en el móvil la dirección de abajo.';
        ui.qr.append(p);
      }
    }

    const opts = [
      { value: '', label: `Automático (${state.autoDevice === 'default' ? 'el predeterminado' : state.autoDevice})` },
      { value: 'default', label: 'El predeterminado del sistema' },
      ...state.devices.map((d) => ({ value: d, label: d })),
    ];
    ui.device.replaceChildren(...opts.map((o) => {
      const el = document.createElement('option');
      el.value = o.value;
      el.textContent = o.label;
      return el;
    }));
    ui.device.value = state.device || '';

    ui.gain.max = String(state.maxGainDb || 40);
    ui.gain.value = String(state.gainDb);
    ui.clean.checked = Boolean(state.clean);
    ui.voiceOnly.checked = Boolean(state.voiceOnly);
    ui.gainOut.textContent = `+${state.gainDb} dB`;
    renderLive();
  }

  function renderLive() {
    const paused = live ? live.paused : state && state.paused;
    const s = live ? live.s : null;
    let tone = 'off';
    let text = 'Sin conexión con el programa';
    if (live) {
      if (s === 'paused') { tone = 'warn'; text = 'Micro en pausa'; }
      else if (s === 'error') { tone = 'err'; text = 'Error del micro'; }
      else if (s === 'live') { tone = 'live'; text = live.n ? `En directo · ${live.n} escuchando` : 'Micro encendido'; }
      else if (s === 'starting') { tone = 'ok'; text = 'Encendiendo…'; }
      else { tone = 'ok'; text = 'Listo · nadie escucha'; }
    }
    ui.pill.dataset.tone = tone;
    ui.pillText.textContent = text;

    ui.meter.style.width = `${Math.round((live && s === 'live' ? live.lvl : 0) * 100)}%`;
    ui.pause.textContent = paused ? 'Reanudar micro' : 'Pausar micro';
    ui.pause.classList.toggle('primary', Boolean(paused));
    ui.pauseNote.textContent = paused ? 'Nadie puede oír nada hasta que lo reanudes.' : '';
    ui.err.textContent = tempErr || (live && s === 'error' && live.err ? live.err : '');

    const list = live ? live.listeners : [];
    const key = JSON.stringify(list) + Math.floor(Date.now() / 1000);
    if (key !== lastListeners) {
      lastListeners = key;
      if (!list.length) {
        const li = document.createElement('li');
        li.className = 'empty';
        li.style.background = 'none';
        li.style.border = '0';
        li.style.padding = '0';
        li.textContent = 'Nadie está escuchando.';
        ui.listeners.replaceChildren(li);
      } else {
        ui.listeners.replaceChildren(...list.map((l) => {
          const li = document.createElement('li');
          const ip = document.createElement('span');
          ip.className = 'ip';
          ip.textContent = l.ip;
          const meta = document.createElement('span');
          meta.className = 'meta';
          meta.textContent = `${l.mode} · ${since(l.since)}`;
          li.append(ip, meta);
          return li;
        }));
      }
    }
  }

  function since(t) {
    const s = Math.max(0, Math.floor((Date.now() - t) / 1000));
    if (s < 60) return `${s} s`;
    const m = Math.floor(s / 60);
    if (m < 60) return `${m} min`;
    return `${Math.floor(m / 60)} h ${m % 60} min`;
  }

  // Estado en vivo. Con la pestaña oculta no pedimos encender el micro.
  let es = null;
  function connect() {
    if (es) es.close();
    const watch = document.visibilityState === 'visible' ? '1' : '0';
    es = new EventSource(`/api/events?monitor=${watch}`);
    es.onmessage = (e) => {
      try { live = JSON.parse(e.data); } catch { return; }
      renderLive();
    };
    es.onerror = () => { live = null; renderLive(); };
  }
  document.addEventListener('visibilitychange', connect);

  ui.copy.addEventListener('click', async () => {
    const link = currentLink();
    if (!link) return;
    try {
      await navigator.clipboard.writeText(link.url);
      ui.copy.textContent = 'Copiado';
    } catch {
      ui.copy.textContent = 'No se pudo';
    }
    setTimeout(() => { ui.copy.textContent = 'Copiar'; }, 1600);
  });

  ui.device.addEventListener('change', () => post('/api/config', { device: ui.device.value || null }).catch(showErr));
  ui.gain.addEventListener('input', () => { ui.gainOut.textContent = `+${ui.gain.value} dB`; });
  ui.gain.addEventListener('change', () => post('/api/config', { gainDb: Number(ui.gain.value) }).catch(showErr));
  ui.voiceOnly.addEventListener('change', () => post('/api/config', { voiceOnly: ui.voiceOnly.checked }).catch(showErr));
  ui.clean.addEventListener('change', () => post('/api/config', { clean: ui.clean.checked }).catch(showErr));
  ui.pause.addEventListener('click', () => {
    const paused = live ? live.paused : state.paused;
    post('/api/config', { paused: !paused }).catch(showErr);
  });
  ui.newLink.addEventListener('click', () => {
    if (!window.confirm('Los móviles que tengan el enlace actual dejarán de oír y tendrán que escanear el QR nuevo. ¿Cambiar el enlace?')) return;
    post('/api/new-link').catch(showErr);
  });

  function showErr(e) {
    tempErr = e.message;
    renderLive();
    setTimeout(() => { tempErr = ''; renderLive(); }, 4000);
  }

  load().catch(() => { ui.url.textContent = 'No puedo hablar con el programa. ¿Sigue abierto?'; });
  connect();
})();
