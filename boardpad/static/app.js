/* boardpad phone app: trackpad + keyboard over an encrypted WebSocket. */
'use strict';
(function () {
  const P = window.BoardpadProto;
  const $ = (s) => document.querySelector(s);
  const now = () => performance.now();
  const LS_CREDS = 'boardpad.creds.v1';
  const LS_SERVER = 'boardpad.server.v1'; // last known .local name, port and IPs of the computer
  const LS_NAME = 'boardpad.name';        // this phone's name on the computer
  const isStandalone = window.navigator.standalone === true ||
    window.matchMedia('(display-mode: standalone)').matches;

  const DEFAULTS = {
    sensitivity: 1.8, acceleration: 0.9, scroll_speed: 1.0,
    natural_scroll: true, inertia: true, tap_to_click: true, haptics: true,
  };
  let settings = Object.assign({}, DEFAULTS);
  let info = null;     // public /info of the computer
  let server = null;   // "ok" payload after authenticating
  let creds = null;    // {id, sk, spk}
  let pairCode = null; // set while pairing
  let pendingCode = null; // a code the user entered or scanned (used if pairing turns out to be needed)
  let justPaired = false;
  let serverOrigin = location.origin; // where the computer is; differs if its IP address changed
  const hashParams = new URLSearchParams(location.hash.slice(1));

  // ===================================================================== viewport
  /* Size the app to the *visible* viewport: follows browser bars, rotation, split
   * view and the on-screen keyboard on every phone and tablet. */
  function fitViewport() {
    const vv = window.visualViewport;
    const h = vv ? vv.height : window.innerHeight;
    const top = vv ? vv.offsetTop : 0;
    const st = document.documentElement.style;
    st.setProperty('--app-h', Math.round(h) + 'px');
    st.setProperty('--app-top', Math.round(top) + 'px');
    if (window.scrollX || window.scrollY) window.scrollTo(0, 0);
  }
  fitViewport();
  window.addEventListener('resize', fitViewport);
  window.addEventListener('orientationchange', () => {
    fitViewport();
    setTimeout(fitViewport, 250); // iOS reports the new size late
    setTimeout(fitViewport, 700);
  });
  if (window.visualViewport) {
    window.visualViewport.addEventListener('resize', fitViewport);
    window.visualViewport.addEventListener('scroll', fitViewport);
  }

  // ===================================================================== credentials
  // The pairing lives in localStorage *and* in the URL fragment (#c=...). The
  // fragment is never sent over the network, and iOS copies the current URL
  // into a Home Screen bookmark, so pairing survives "Add to Home Screen" even
  // though the Home Screen app gets its own empty storage.
  function encodeCreds(c) { return c.id + '.' + P.b64e(c.sk) + '.' + P.b64e(c.spk); }
  function decodeCreds(s) {
    try {
      const [id, sk, spk] = String(s).split('.');
      const k = P.b64d(sk), p = P.b64d(spk);
      if (!/^[0-9a-f]{16}$/.test(id) || k.length !== 32 || p.length !== 32) return null;
      return { id, sk: k, spk: p };
    } catch (e) { return null; }
  }
  function storeCreds(c) {
    try { localStorage.setItem(LS_CREDS, encodeCreds(c)); } catch (e) { /* private mode */ }
    history.replaceState(null, '', location.pathname + '#c=' + encodeCreds(c));
  }
  function clearCreds() {
    creds = null;
    try { localStorage.removeItem(LS_CREDS); } catch (e) { /* ignore */ }
    history.replaceState(null, '', location.pathname);
  }
  function loadCreds() {
    const fromHash = hashParams.get('c') && decodeCreds(hashParams.get('c'));
    let stored = null;
    try { stored = decodeCreds(localStorage.getItem(LS_CREDS)); } catch (e) { /* ignore */ }
    const c = fromHash || stored;
    if (c) storeCreds(c);
    return c;
  }
  function lsGet(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
  function lsSet(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* ignore */ } }
  function recalledServer() { try { return JSON.parse(lsGet(LS_SERVER)) || {}; } catch (e) { return {}; } }

  // ===================================================================== connection
  let ws = null, ch = null, connected = false, connecting = false;
  let backoff = 400, retryTimer = null, pingTimer = null, lastRx = 0, rtt = null;
  let paused = false;

  function wsUrl() { return serverOrigin.replace(/^http/, 'ws') + '/ws'; }

  function send(msg) {
    if (!connected || !ws || ws.readyState !== 1) return false;
    try { ws.send(ch.seal(msg)); return true; } catch (e) { return false; }
  }

  function connect() {
    clearTimeout(retryTimer);
    if (!creds && !pairCode) { showConnect('choices'); return; }
    if (ws) { const old = ws; ws = null; try { old.close(); } catch (e) { /* ignore */ } }
    connected = false; connecting = true; paused = false;
    const mode = pairCode ? 'pair' : 'conn';
    const ident = mode === 'pair' ? P.newIdentity() : P.identityFromSecret(creds.sk);
    const hs = P.startHandshake(mode, ident, mode === 'pair' ? { code: pairCode } : { id: creds.id, spk: creds.spk });
    setStatus('wait', mode === 'pair' ? 'Pairing…' : 'Connecting…');
    let sock;
    try { sock = new WebSocket(wsUrl()); } catch (e) { scheduleRetry(); return; }
    sock.binaryType = 'arraybuffer';
    ws = sock;
    let phase = 'hs';
    lastRx = now();
    sock.onopen = () => { if (sock === ws) sock.send(JSON.stringify(hs.hello)); };
    sock.onmessage = (ev) => {
      if (sock !== ws) return;
      lastRx = now();
      if (phase === 'hs') {
        let r;
        try { r = hs.complete(JSON.parse(ev.data)); } catch (e) {
          ws = null;
          try { sock.close(); } catch (e2) { /* ignore */ }
          if (e.code === 'spk' && pendingCode) {
            // A different computer (or boardpad was reset): pair with the code we have.
            pairCode = pendingCode; connect(); return;
          }
          connected = false; connecting = false;
          if (e.code === 'spk') {
            fail('identity', 'The computer’s identity changed (boardpad was reset, or another device is pretending to be it). Connect again only if you reset boardpad.');
          } else {
            scheduleRetry();
          }
          return;
        }
        ch = r.channel;
        phase = 'auth';
        if (mode === 'pair') {
          sock._pairIdent = ident; sock._spk = r.spk;
          sock.send(ch.seal(['pair', { ua: deviceInfo(), name: lsGet(LS_NAME) || '' }]));
        } else {
          sock.send(ch.seal(['auth']));
        }
        return;
      }
      let msg;
      try { msg = ch.open(ev.data); } catch (e) { sock.close(); return; }
      onServerMessage(sock, msg);
    };
    sock.onclose = (ev) => { if (sock === ws) onClosed(ev.code, ev.reason); };
    sock.onerror = () => { /* onclose follows */ };
  }

  function onServerMessage(sock, msg) {
    const t = msg[0];
    if (t === 'paired') {
      creds = { id: msg[1].id, sk: sock._pairIdent.secretKey, spk: sock._spk };
      storeCreds(creds);
      pairCode = null;
      justPaired = true;
    } else if (t === 'ok') {
      server = msg[1];
      connected = true; connecting = false; backoff = 400;
      pendingCode = null;
      Object.assign(settings, server.settings || {});
      info = Object.assign(info || {}, { mdns: server.mdns, port: server.port, ips: server.ips || [], os: server.os });
      lsSet(LS_NAME, server.name);
      lsSet(LS_SERVER, JSON.stringify({ mdns: server.mdns, port: server.port, ips: server.ips || [] }));
      applyOsLabels(server.os);
      renderSettings();
      hideConnect();
      setStatus('ok', 'Connected');
      $('#pad').classList.remove('disconnected');
      $('#padMsg').textContent = '';
      clearInterval(pingTimer);
      ping();
      pingTimer = setInterval(ping, 2000);
      const paired = justPaired;
      justPaired = false;
      if (paired || serverOrigin !== location.origin) afterConnect(paired);
    } else if (t === 'p') {
      rtt = Math.round(now() - msg[1]);
      setStatus('ok', 'Connected · ' + rtt + ' ms');
    } else if (t === 'settings') {
      Object.assign(settings, msg[1]);
      renderSettings();
    }
  }

  function ping() {
    if (!send(['p', Math.round(now() * 10) / 10])) return;
  }

  function onClosed(code, reason) {
    const wasConnected = connected;
    ws = null; ch = null; connected = false; connecting = false;
    clearInterval(pingTimer);
    resetInputState();
    $('#pad').classList.add('disconnected');
    if (code === 4001) {
      clearCreds();
      if (pendingCode) { pairCode = pendingCode; connect(); return; } // removed, but we have a fresh code
      fail('removed', 'This phone is no longer paired with the computer (it was removed or reset). Connect it again:');
    } else if (code === 4003) {
      pairCode = null; pendingCode = null;
      fail('code', 'Wrong code: ' + (reason || 'check it and try again') + '.');
    } else if (code === 4004) {
      pairCode = null; pendingCode = null;
      fail('code', (reason ? reason[0].toUpperCase() + reason.slice(1) : 'That code is not valid any more') +
        '. Press Enter in the boardpad terminal for a new code.');
    } else if (code === 4009) {
      paused = true;
      setStatus('bad', 'Opened in another window · tap to use here');
      $('#padMsg').textContent = 'boardpad is active in another window or tab.';
    } else {
      scheduleRetry();
      armChoices(wasConnected ? 6000 : 2500);
    }
  }

  function scheduleRetry() {
    clearTimeout(retryTimer);
    const delay = backoff;
    backoff = Math.min(Math.round(backoff * 1.6), 4000);
    setStatus('wait', delay >= 1500 ? 'Offline · retrying…' : 'Reconnecting…');
    $('#padMsg').textContent = 'Not connected. Is boardpad running on the computer, on the same Wi-Fi?';
    retryTimer = setTimeout(connect, delay);
  }

  function fail(kind, text) {
    clearTimeout(retryTimer);
    setStatus('bad', kind === 'code' ? 'Pairing failed' : 'Not paired');
    showConnect('choices', text, true);
  }

  // Detect dead connections quickly (Wi-Fi changes, the computer sleeping...).
  setInterval(() => {
    if (ws && (connected || connecting) && now() - lastRx > 6500) {
      const dead = ws; ws = null;
      try { dead.close(); } catch (e) { /* ignore */ }
      onClosed(1006, '');
    }
  }, 1000);

  function reconnectNow() {
    if (paused || (!connected && !connecting)) {
      backoff = 400;
      if (creds || pairCode) connect();
    }
  }
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') { fitViewport(); reconnectNow(); }
    else { releaseEverything(); }
  });
  window.addEventListener('pageshow', reconnectNow);
  window.addEventListener('online', reconnectNow);
  window.addEventListener('focus', reconnectNow);

  function deviceInfo() {
    const ua = navigator.userAgent;
    const m = ua.match(/(iPhone|iPad|iPod).*?OS (\d+)_(\d+)/);
    if (m) return m[1] + ' · iOS ' + m[2] + '.' + m[3];
    if (/Android/.test(ua)) return (/Mobile/.test(ua) ? 'Android phone' : 'Android tablet');
    return (navigator.platform || 'browser').slice(0, 40);
  }

  // ===================================================================== after connecting
  async function probe(origin, ms) {
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), ms || 2500);
    try {
      const r = await fetch(origin + '/info', { signal: ctl.signal, cache: 'no-store' });
      const j = await r.json();
      return j && j.app === 'boardpad' ? j : null;
    } catch (e) { return null; } finally { clearTimeout(timer); }
  }

  async function afterConnect(paired) {
    const elsewhere = serverOrigin !== location.origin;
    if (isStandalone) {
      // A Home Screen app can't move to another address; it keeps working until closed.
      if (elsewhere && !location.hostname.endsWith('.local')) showTip('moved');
      return;
    }
    // In the browser: move to the best stable address, so reloads and bookmarks work.
    let target = serverOrigin;
    if (paired && info && info.mdns && location.hostname.toLowerCase() !== info.mdns.toLowerCase()) {
      const mdnsOrigin = location.protocol + '//' + info.mdns + ':' + info.port;
      const j = await probe(mdnsOrigin);
      if (j && j.spk === P.b64e(creds.spk)) target = mdnsOrigin;
    }
    if (target !== location.origin) {
      location.replace(target + '/#c=' + encodeCreds(creds) + (paired ? '&new=1' : ''));
      return;
    }
    if (paired) showTip(location.hostname.endsWith('.local') ? 'paired' : 'paired-ip');
  }

  function showTip(kind) {
    $('#tipTitle').textContent = kind === 'moved' ? 'Connected ✓' : 'Paired ✓';
    $('#tipA2hs').classList.toggle('hidden', kind === 'moved');
    $('#tipIp').classList.toggle('hidden', kind !== 'paired-ip');
    const moved = $('#tipMoved');
    moved.classList.toggle('hidden', kind !== 'moved');
    moved.textContent = kind === 'moved'
      ? 'Your computer’s address changed to ' + serverOrigin.replace(/^https?:\/\//, '') +
        '. boardpad works until you close it. To fix the Home Screen icon, open that address in the browser (or scan the QR with the camera app) and add it to the Home Screen again.'
      : '';
    show('#tip');
  }
  $('#tipOk').addEventListener('click', () => hide('#tip'));

  // ===================================================================== UI helpers
  function show(sel) { $(sel).classList.remove('hidden'); }
  function hide(sel) { $(sel).classList.add('hidden'); }
  function setStatus(kind, text) {
    const pill = $('#status');
    pill.className = 'pill ' + kind;
    $('#statusText').textContent = text;
  }
  $('#status').addEventListener('click', () => { if (!connected) { paused = false; reconnectNow(); } });

  // ===================================================================== connect screen
  /* Shown whenever there is no working connection: never a blank page. 'connecting'
   * is a brief splash; 'choices' offers exactly two ways back in: Scan QR / Enter code. */
  let choicesTimer = 0;
  const DEFAULT_MSG = {
    connecting: 'Connecting to your computer…',
    busy: 'Connecting…',
    choices: 'Connect this phone to your computer.',
  };
  function unreachableText() {
    return 'Can’t reach your computer. Is boardpad running (boardpad start) on the same Wi-Fi? Still trying…';
  }
  function showConnect(mode, text, isError) {
    closeKeyboard();
    releaseEverything();
    const msg = $('#connectMsg');
    msg.textContent = text || DEFAULT_MSG[mode];
    msg.classList.toggle('error', !!isError);
    $('#choices').classList.toggle('hidden', mode !== 'choices');
    $('#connectHint').classList.toggle('hidden', mode !== 'choices');
    if (mode !== 'choices') hide('#codeForm');
    show('#connect');
  }
  function hideConnect() {
    clearTimeout(choicesTimer); choicesTimer = 0;
    hide('#codeForm');
    hide('#connect');
  }
  function armChoices(ms) {
    if (choicesTimer) return;
    choicesTimer = setTimeout(() => {
      choicesTimer = 0;
      if (!connected) showConnect('choices', unreachableText());
    }, ms);
  }

  $('#codeBtn').addEventListener('click', () => {
    show('#codeForm');
    $('#codeInput').focus();
  });
  $('#codeInput').addEventListener('input', (e) => {
    const c = P.normalizeCode(e.target.value).slice(0, 8);
    e.target.value = c.length > 4 ? c.slice(0, 4) + '-' + c.slice(4) : c;
  });
  $('#codeInput').addEventListener('blur', () => setTimeout(fitViewport, 50));
  $('#codeForm').addEventListener('submit', (e) => {
    e.preventDefault();
    const code = P.normalizeCode($('#codeInput').value);
    if (code.length !== 8) { showConnect('choices', 'The code has 8 characters, like K7QM-3XPD.', true); show('#codeForm'); return; }
    $('#codeInput').blur();
    useCode(code);
  });

  /* The last two code characters carry the last number of the computer's IPv4
   * address, so a code still finds the computer after its IP address changed. */
  function ipHint(code) {
    const a = P.ALPHABET;
    const v = a.indexOf(code[6]) * a.length + a.indexOf(code[7]);
    return v >= 0 && v <= 255 ? v : null;
  }
  const IPV4 = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/;

  async function findComputer(code, preferred) {
    const rec = recalledServer();
    const pref = preferred ? new URL(preferred) : null;
    const proto = pref ? pref.protocol : location.protocol;
    const port = (pref && pref.port) || location.port || String(rec.port || (info && info.port) || 8765);
    const list = [];
    const add = (host) => { if (host) { const o = proto + '//' + host + ':' + port; if (!list.includes(o)) list.push(o); } };
    if (pref) list.push(pref.origin);
    add(location.hostname);
    add(rec.mdns || (info && info.mdns));
    const hint = ipHint(code);
    if (hint !== null) {
      const bases = [location.hostname].concat(rec.ips || [], (info && info.ips) || []);
      for (const b of bases) { const m = IPV4.exec(b || ''); if (m) add(m[1] + '.' + m[2] + '.' + m[3] + '.' + hint); }
    }
    const results = await Promise.all(list.map((o) => probe(o, 2500)));
    for (let i = 0; i < list.length; i++) if (results[i]) return { origin: list[i], info: results[i] };
    return null;
  }

  async function useCode(code, preferredOrigin) {
    code = P.normalizeCode(code);
    showConnect('busy', 'Looking for your computer…');
    const found = await findComputer(code, preferredOrigin);
    if (!found) {
      showConnect('choices', 'Can’t find your computer. Check that boardpad is running and the phone is on the same Wi-Fi, then try again.', true);
      return;
    }
    serverOrigin = found.origin;
    info = found.info;
    pendingCode = code;
    // Still paired with this computer? Then just reconnect; the code stays unused.
    pairCode = creds && found.info.spk === P.b64e(creds.spk) ? null : code;
    showConnect('busy', pairCode ? 'Pairing…' : 'Reconnecting…');
    backoff = 400;
    connect();
    armChoices(6000);
  }

  function startPairing(code) {
    // Opened from the QR link (#p=CODE): reconnect if already paired, otherwise pair.
    pendingCode = code;
    pairCode = creds ? null : code;
    showConnect('busy', creds ? 'Connecting…' : 'Pairing…');
    backoff = 400;
    connect();
    armChoices(6000);
  }

  // ===================================================================== QR scanning
  /* Live camera needs a secure page (HTTPS); on plain HTTP the browser hides
   * the camera API, so we take a photo of the QR and decode it here instead. */
  let jsqrLoading = null;
  function loadJsQR() {
    if (window.jsQR) return Promise.resolve();
    if (!jsqrLoading) {
      jsqrLoading = new Promise((resolve, reject) => {
        const s = document.createElement('script');
        s.src = '/jsQR.js';
        s.onload = () => resolve();
        s.onerror = () => { jsqrLoading = null; reject(new Error('jsQR')); };
        document.head.appendChild(s);
      });
    }
    return jsqrLoading;
  }

  function isLanHost(h) {
    h = h.toLowerCase();
    return /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|127\.|169\.254\.)/.test(h) ||
      h.endsWith('.local') || h === 'localhost' || h === '[::1]';
  }

  function handleQrText(text) {
    let url = null;
    try { url = new URL(String(text).trim()); } catch (e) { /* not a URL */ }
    if (url && (url.protocol === 'http:' || url.protocol === 'https:')) {
      const code = new URLSearchParams(url.hash.slice(1)).get('p');
      if (!isLanHost(url.hostname) || !code) {
        showConnect('choices', 'That QR code isn’t from boardpad on your network.', true);
        return;
      }
      useCode(code, url.origin);
      return;
    }
    const code = P.normalizeCode(text);
    if (code.length === 8) { useCode(code); return; }
    showConnect('choices', 'That QR code isn’t from boardpad.', true);
  }

  async function decodePhoto(file) {
    await loadJsQR();
    const url = URL.createObjectURL(file);
    try {
      const img = new Image();
      img.src = url;
      await img.decode();
      const canvas = document.createElement('canvas');
      const ctx = canvas.getContext('2d', { willReadFrequently: true });
      for (const max of [1000, 1600, 700]) {
        const scale = Math.min(1, max / Math.max(img.naturalWidth, img.naturalHeight));
        const w = Math.max(1, Math.round(img.naturalWidth * scale));
        const h = Math.max(1, Math.round(img.naturalHeight * scale));
        canvas.width = w; canvas.height = h;
        ctx.drawImage(img, 0, 0, w, h);
        const r = window.jsQR(ctx.getImageData(0, 0, w, h).data, w, h, { inversionAttempts: 'attemptBoth' });
        if (r && r.data) return r.data;
      }
      return null;
    } finally {
      URL.revokeObjectURL(url);
    }
  }

  $('#photoInput').addEventListener('change', async (e) => {
    const file = e.target.files && e.target.files[0];
    e.target.value = '';
    if (!file) return;
    showConnect('busy', 'Reading the QR code…');
    let text = null;
    try { text = await decodePhoto(file); } catch (err) { text = null; }
    if (text) handleQrText(text);
    else showConnect('choices', 'No QR code found in that photo. Try again closer and straight on, or use Enter code.', true);
  });

  let scanStream = null, scanTimer = 0;
  const canLiveScan = () => window.isSecureContext && navigator.mediaDevices && navigator.mediaDevices.getUserMedia;
  $('#scanBtn').addEventListener('click', () => {
    if (canLiveScan()) startLiveScan();
    else $('#photoInput').click(); // opens the camera to take a photo of the QR
  });

  async function startLiveScan() {
    show('#scanner');
    $('#scanMsg').textContent = 'Point the camera at the QR code in the terminal.';
    try {
      await loadJsQR();
      scanStream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: 'environment' } }, audio: false });
    } catch (e) {
      stopLiveScan();
      showConnect('choices', 'The camera isn’t available (permission denied?). Use Enter code, or allow the camera and try again.', true);
      return;
    }
    const v = $('#scanVideo');
    v.srcObject = scanStream;
    try { await v.play(); } catch (e) { /* autoplay attribute covers it */ }
    const canvas = document.createElement('canvas');
    const ctx = canvas.getContext('2d', { willReadFrequently: true });
    const tick = () => {
      if (!scanStream) return;
      if (v.readyState >= 2 && v.videoWidth) {
        const scale = Math.min(1, 720 / Math.max(v.videoWidth, v.videoHeight));
        const w = Math.round(v.videoWidth * scale), h = Math.round(v.videoHeight * scale);
        canvas.width = w; canvas.height = h;
        ctx.drawImage(v, 0, 0, w, h);
        const r = window.jsQR(ctx.getImageData(0, 0, w, h).data, w, h, { inversionAttempts: 'attemptBoth' });
        if (r && r.data) { stopLiveScan(); handleQrText(r.data); return; }
      }
      scanTimer = setTimeout(tick, 150);
    };
    tick();
  }
  function stopLiveScan() {
    clearTimeout(scanTimer);
    if (scanStream) scanStream.getTracks().forEach((t) => t.stop());
    scanStream = null;
    $('#scanVideo').srcObject = null;
    hide('#scanner');
  }
  $('#scanCancel').addEventListener('click', stopLiveScan);
  $('#scanPhoto').addEventListener('click', () => { stopLiveScan(); $('#photoInput').click(); });

  // haptic feedback: iOS 18+ ticks when a <input switch> is toggled via its label.
  const hapticLabel = document.createElement('label');
  hapticLabel.className = 'haptic';
  hapticLabel.setAttribute('aria-hidden', 'true');
  const hapticInput = document.createElement('input');
  hapticInput.type = 'checkbox';
  hapticInput.setAttribute('switch', '');
  hapticInput.tabIndex = -1;
  hapticLabel.appendChild(hapticInput);
  document.body.appendChild(hapticLabel);
  const isIOS = /iPhone|iPad|iPod/.test(navigator.userAgent) ||
    (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  function haptic() {
    if (!settings.haptics || !isIOS) return; // the trick only works on iOS
    const had = document.activeElement;
    try { hapticLabel.click(); } catch (e) { /* unsupported */ }
    // Clicking the label can move focus to the switch, which would close the phone's keyboard.
    if (had && had.id === 'typer' && document.activeElement !== had) {
      try { had.focus({ preventScroll: true }); } catch (e) { had.focus(); }
    }
  }

  // ===================================================================== modifiers
  const MODS = ['shift', 'ctrl', 'alt', 'meta'];
  const mod = {};
  for (const m of MODS) mod[m] = { state: 'off', held: 0, used: false, engaged: false, downAt: 0, lastTapAt: 0 };
  const fn = { state: 'off', held: 0, used: false, downAt: 0, lastTapAt: 0 };
  const isOn = (s) => s.held > 0 || s.state !== 'off';

  /* Modifiers physically held on the phone are pressed on the computer only
   * when needed (a key or click happens), so a lone tap never sends e.g. a
   * bare Win key. Tapped (latched) modifiers apply to the next key or click;
   * tap twice quickly to lock them. */
  function engageHeld() {
    for (const m of MODS) {
      const s = mod[m];
      if (s.held > 0) {
        s.used = true;
        if (!s.engaged) { send(['kd', m]); s.engaged = true; }
      }
    }
    if (fn.held > 0) fn.used = true;
  }
  function latchedMods() { return MODS.filter((m) => mod[m].state !== 'off' && !mod[m].engaged); }
  function consumeLatched() {
    let changed = false;
    for (const m of MODS) if (mod[m].state === 'latched') { mod[m].state = 'off'; changed = true; }
    if (fn.state === 'latched') { fn.state = 'off'; changed = true; }
    if (changed) renderKeys();
  }
  function beginPointerMods() {
    engageHeld();
    const extra = latchedMods();
    for (const m of extra) send(['kd', m]);
    return extra;
  }
  function endPointerMods(extra) {
    if (!extra) return;
    for (let i = extra.length - 1; i >= 0; i--) send(['ku', extra[i]]);
    if (extra.length) consumeLatched();
  }

  function tapToggle(s, t) {
    if (s.state === 'off') { s.state = 'latched'; s.lastTapAt = t; }
    else if (s.state === 'latched' && t - s.lastTapAt < 450) s.state = 'locked';
    else s.state = 'off';
  }
  function modDown(m) {
    const s = mod[m];
    s.held++;
    if (s.held === 1) { s.used = false; s.downAt = now(); }
    renderKeys();
  }
  function modUp(m) {
    const s = mod[m];
    s.held = Math.max(0, s.held - 1);
    if (s.held > 0) return;
    if (s.engaged) { send(['ku', m]); s.engaged = false; }
    if (!s.used) {
      const t = now();
      if (t - s.downAt > 500) {
        if (m === 'meta' || m === 'alt') { send(['k', m, []]); s.state = 'off'; } // long press alone = bare key
      } else {
        tapToggle(s, t);
      }
    }
    renderKeys();
  }
  function fnDown() { fn.held++; if (fn.held === 1) { fn.used = false; fn.downAt = now(); } renderKeys(); }
  function fnUp() {
    fn.held = Math.max(0, fn.held - 1);
    if (fn.held === 0 && !fn.used && now() - fn.downAt < 500) tapToggle(fn, now());
    renderKeys();
  }

  // ===================================================================== computer keys
  /* A slim strip of keys the phone's own keyboard doesn't have: this computer's
   * modifiers in its native order and labels, esc, tab and arrows. fn shows
   * F1-F12 and turns the arrows into home/pg-up/pg-down/end.
   * key def fields: k named key | mod | fn | rep: auto-repeat | fk/fl: key/label with fn */
  const KEYDEFS = {
    esc: { k: 'esc', l: 'esc' },
    tab: { k: 'tab', l: 'tab' },
    shift: { mod: 'shift', l: '⇧', a: 'shift' },
    ctrl: { mod: 'ctrl', l: 'ctrl' },
    alt: { mod: 'alt', l: 'alt' },
    meta: { mod: 'meta', l: 'win' },
    fn: { fn: true, l: 'fn' },
    left: { k: 'left', l: '←', fk: 'home', fl: 'home', rep: true },
    up: { k: 'up', l: '↑', fk: 'pageup', fl: 'pg↑', rep: true },
    down: { k: 'down', l: '↓', fk: 'pagedown', fl: 'pg↓', rep: true },
    right: { k: 'right', l: '→', fk: 'end', fl: 'end', rep: true },
  };
  // Modifier order and labels as on that computer's own keyboard.
  const OS_KEYS = {
    windows: { order: ['esc', 'tab', 'shift', 'ctrl', 'meta', 'alt', 'fn', 'left', 'up', 'down', 'right'],
      labels: { ctrl: ['ctrl', 'control'], meta: ['win', 'windows'], alt: ['alt', 'alt'] } },
    macos: { order: ['esc', 'tab', 'shift', 'fn', 'ctrl', 'alt', 'meta', 'left', 'up', 'down', 'right'],
      labels: { ctrl: ['⌃', 'control'], alt: ['⌥', 'option'], meta: ['⌘', 'command'] } },
    linux: { order: ['esc', 'tab', 'shift', 'ctrl', 'meta', 'alt', 'fn', 'left', 'up', 'down', 'right'],
      labels: { ctrl: ['ctrl', 'control'], meta: ['❖', 'super'], alt: ['alt', 'alt'] } },
  };
  let keysOs = 'windows';

  const keyEls = [];
  const mainKeyEls = {};
  function makeKey(def, cls) {
    const el = document.createElement('div');
    el.className = 'key ' + (cls || '');
    el.setAttribute('role', 'button');
    el._def = def;
    keyEls.push(el);
    return el;
  }
  function buildKeyboard() {
    const kbd = $('#kbd');
    const fRow = document.createElement('div');
    fRow.className = 'row';
    fRow.dataset.fn = '1';
    for (let i = 1; i <= 12; i++) fRow.appendChild(makeKey({ k: 'f' + i, l: 'F' + i }, 'small'));
    const main = document.createElement('div');
    main.className = 'row main';
    for (const name of Object.keys(KEYDEFS)) {
      const def = Object.assign({ name }, KEYDEFS[name]);
      mainKeyEls[name] = makeKey(def, def.mod || def.fn ? 'mod' : '');
    }
    kbd.append(fRow, main);
    applyOsLabels(keysOs);
  }

  function renderKeys() {
    const fnOn = isOn(fn);
    document.body.classList.toggle('fn', fnOn);
    for (const el of keyEls) {
      const d = el._def;
      const label = fnOn && d.fl ? d.fl : (d.osl || d.l);
      if (el.textContent !== label) el.textContent = label;
      el.setAttribute('aria-label', fnOn && d.fk ? d.fk : (d.osa || d.a || d.k || d.mod || 'fn'));
      const s = d.mod ? mod[d.mod] : d.fn ? fn : null;
      if (s) {
        el.classList.toggle('held', s.held > 0);
        el.classList.toggle('latched', s.state === 'latched');
        el.classList.toggle('locked', s.state === 'locked');
      }
    }
  }

  function applyOsLabels(os) {
    keysOs = OS_KEYS[os] ? os : 'windows';
    const spec = OS_KEYS[keysOs];
    const main = $('#kbd .row.main');
    for (const name of spec.order) {
      const el = mainKeyEls[name];
      const lab = spec.labels[name];
      el._def.osl = lab ? lab[0] : null;
      el._def.osa = lab ? lab[1] : null;
      el.classList.toggle('glyph', [...(el._def.osl || el._def.l)].length === 1 && !el._def.k); // ⇧ ⌃ ⌥ ⌘ ❖
      main.appendChild(el); // (re)orders the strip
    }
    document.body.dataset.os = keysOs;
    renderKeys();
  }

  /** Send one strip key press; returns the message so key-repeat can resend it. */
  function pressKey(d) {
    for (const m of MODS) if (mod[m].held > 0) mod[m].used = true; // a chord, not a lone modifier tap
    if (fn.held > 0) fn.used = true;
    const name = isOn(fn) && d.fk ? d.fk : d.k;
    engageHeld();
    const msg = ['k', name, latchedMods()];
    send(msg);
    consumeLatched();
    return msg;
  }

  const keyTouches = new Map(); // touch id -> {el, def, timers}
  function keyStart(t, el) {
    const d = el._def;
    el.classList.add('down');
    const kt = { el, def: d, delay: 0, interval: 0 };
    keyTouches.set(t.identifier, kt);
    haptic();
    if (d.mod) { modDown(d.mod); return; }
    if (d.fn) { fnDown(); return; }
    if (!connected) { flashOffline(); }
    const msg = pressKey(d);
    if (d.rep) {
      kt.delay = setTimeout(() => {
        kt.interval = setInterval(() => send(msg), 55);
      }, 420);
    }
  }
  function keyEnd(id) {
    const kt = keyTouches.get(id);
    if (!kt) return;
    keyTouches.delete(id);
    clearTimeout(kt.delay); clearInterval(kt.interval);
    kt.el.classList.remove('down');
    if (kt.def.mod) modUp(kt.def.mod);
    else if (kt.def.fn) fnUp();
  }

  function flashOffline() {
    const pill = $('#status');
    pill.animate([{ transform: 'scale(1)' }, { transform: 'scale(1.12)' }, { transform: 'scale(1)' }], { duration: 300 });
  }

  // ===================================================================== trackpad
  const TAP_MS = 220, TAP_SLOP = 9, DOUBLE_TAP_MS = 230, DRAG_HOLD_MS = 170, MULTI_TAP_MS = 320, SCROLL_SLOP = 7;
  const padEl = $('#pad');
  const pad = {
    touches: new Map(), g: null, pending: null,
    lastMoveT: 0, speed: 0, lastScrollT: 0, svx: 0, svy: 0, inertia: 0, dragId: null,
  };

  function sendClick(button, count) {
    const extra = beginPointerMods();
    send(['c', button, count]);
    endPointerMods(extra);
    haptic();
  }
  function flushPendingClick() {
    const p = pad.pending;
    if (!p) return;
    clearTimeout(p.timer);
    pad.pending = null;
    sendClick('left', 1);
  }
  function startDrag() {
    const g = pad.g;
    if (!g || g.mode === 'drag') return;
    clearTimeout(g.holdTimer);
    g.mode = 'drag';
    g.mods = beginPointerMods();
    send(['d', 'left']);
    padEl.classList.add('dragging');
    haptic();
  }
  function endDrag() {
    const g = pad.g;
    send(['u', 'left']);
    endPointerMods(g && g.mods);
    padEl.classList.remove('dragging');
  }

  function sendMove(dx, dy, t) {
    const dt = Math.min(Math.max(t - pad.lastMoveT, 4), 100);
    pad.lastMoveT = t;
    const v = Math.hypot(dx, dy) / dt; // CSS px per ms
    pad.speed = pad.speed * 0.4 + v * 0.6;
    const gain = settings.sensitivity *
      (1 + settings.acceleration * Math.min(Math.max(pad.speed - 0.12, 0) * 1.25, 4));
    const mx = Math.round(dx * gain * 100) / 100, my = Math.round(dy * gain * 100) / 100;
    // The send time lets the computer tell Wi-Fi hiccups apart and smooth them over.
    if (mx || my) send(['m', mx, my, Math.round(now() * 10) / 10]);
  }

  function emitScroll(dx, dy) {
    // Wheel units (120 = one notch). Natural: content follows the fingers.
    const k = 2.4 * settings.scroll_speed * (settings.natural_scroll ? 1 : -1);
    const h = Math.round(-dx * k * 100) / 100, v = Math.round(dy * k * 100) / 100;
    if (h || v) send(['s', h, v]);
  }
  function sendScroll(dx, dy, t) {
    const dt = Math.min(Math.max(t - pad.lastScrollT, 4), 100);
    pad.lastScrollT = t;
    pad.svx = pad.svx * 0.4 + (dx / dt) * 0.6;
    pad.svy = pad.svy * 0.4 + (dy / dt) * 0.6;
    emitScroll(dx, dy);
  }
  function startInertia() {
    let vx = pad.svx, vy = pad.svy;
    if (Math.hypot(vx, vy) < 0.25 || now() - pad.lastScrollT > 80) return;
    let last = now();
    const step = (t) => {
      const dt = Math.min(t - last, 50);
      last = t;
      emitScroll(vx * dt, vy * dt);
      const decay = Math.exp(-dt / 325);
      vx *= decay; vy *= decay;
      pad.inertia = (Math.hypot(vx, vy) > 0.02 && connected) ? requestAnimationFrame(step) : 0;
    };
    pad.inertia = requestAnimationFrame(step);
  }
  function stopInertia() { if (pad.inertia) { cancelAnimationFrame(pad.inertia); pad.inertia = 0; } }

  function centroid() {
    let x = 0, y = 0;
    for (const p of pad.touches.values()) { x += p.x; y += p.y; }
    const n = pad.touches.size || 1;
    return { x: x / n, y: y / n };
  }

  function padStart(t) {
    stopInertia();
    $('#padHint').classList.add('faded');
    const tm = now();
    if (pad.touches.size === 0) {
      padRect = null; // re-read once per gesture (rotation, keyboard, browser bars)
      let second = false;
      const pc = pad.pending;
      if (pc) {
        if (tm - pc.t < DOUBLE_TAP_MS && Math.hypot(t.clientX - pc.x, t.clientY - pc.y) < 80) {
          clearTimeout(pc.timer); pad.pending = null; second = true;
        } else {
          flushPendingClick();
        }
      }
      pad.g = { t0: tm, max: 0, moved: false, mode: 'none', second, holdTimer: 0, mods: null };
      if (second) pad.g.holdTimer = setTimeout(startDrag, DRAG_HOLD_MS);
      pad.dragId = t.identifier;
    }
    const g = pad.g;
    pad.touches.set(t.identifier, { x: t.clientX, y: t.clientY, x0: t.clientX, y0: t.clientY, dot: makeDot(t) });
    g.max = Math.max(g.max, pad.touches.size);
    if (pad.touches.size >= 2 && g.mode !== 'drag' && g.second) {
      // a second finger landed during a would-be double tap: it was a single click after all
      clearTimeout(g.holdTimer); g.second = false; sendClick('left', 1);
    }
    pad.lastMoveT = tm; pad.speed = 0;
    pad.lastScrollT = tm; pad.svx = pad.svy = 0;
  }

  function padMove(list) {
    const g = pad.g;
    if (!g) return;
    const tm = now();
    const before = centroid();
    let dragDx = 0, dragDy = 0, slop = false;
    for (const t of list) {
      const p = pad.touches.get(t.identifier);
      if (!p) continue;
      if (t.identifier === pad.dragId || pad.touches.size === 1) {
        dragDx += t.clientX - p.x; dragDy += t.clientY - p.y;
      }
      p.x = t.clientX; p.y = t.clientY;
      moveDot(p);
      if (Math.hypot(p.x - p.x0, p.y - p.y0) > (pad.touches.size > 1 ? SCROLL_SLOP : TAP_SLOP)) slop = true;
    }
    if (slop) g.moved = true;
    if (pad.touches.size === 1 || g.mode === 'drag') {
      if (g.second && g.mode !== 'drag' && g.moved) startDrag();
      if (g.mode === 'none') g.mode = 'move';
      sendMove(dragDx, dragDy, tm);
    } else {
      const after = centroid();
      if (g.mode !== 'scroll' && g.moved) {
        g.mode = 'scroll';
        g.mods = beginPointerMods();
      }
      if (g.mode === 'scroll') sendScroll(after.x - before.x, after.y - before.y, tm);
    }
  }

  function padEnd(id) {
    const p = pad.touches.get(id);
    if (!p) return;
    removeDot(p);
    pad.touches.delete(id);
    const g = pad.g;
    if (!g) return;
    if (pad.touches.size > 0) {
      if (id === pad.dragId) pad.dragId = pad.touches.keys().next().value;
      return;
    }
    const tm = now();
    const dur = tm - g.t0;
    clearTimeout(g.holdTimer);
    const held = anyButtonHeld();
    if (g.mode === 'drag') {
      endDrag();
    } else if (held && g.mode !== 'scroll') {
      // A Left/Right button is held: taps here would click on top of it and break the drag.
    } else if (g.second) {
      sendClick('left', 2); // double tap -> double click
    } else if (g.max === 1 && !g.moved && dur < TAP_MS) {
      if (settings.tap_to_click) {
        // Wait briefly: a second tap turns this into a double click or a drag.
        pad.pending = { t: tm, x: p.x, y: p.y, timer: setTimeout(flushPendingClick, DOUBLE_TAP_MS) };
      }
    } else if (g.max === 2 && g.mode !== 'scroll' && dur < MULTI_TAP_MS) {
      sendClick('right', 1);
    } else if (g.max >= 3 && g.mode !== 'scroll' && dur < MULTI_TAP_MS) {
      sendClick('middle', 1);
    } else if (g.mode === 'scroll') {
      const hadMods = g.mods && g.mods.length;
      endPointerMods(g.mods);
      if (settings.inertia && !hadMods && !MODS.some((m) => mod[m].engaged)) startInertia();
    }
    pad.g = null;
  }

  function makeDot(t) {
    const d = document.createElement('div');
    d.className = 'touch-dot';
    padEl.appendChild(d);
    const p = { dot: d, x: t.clientX, y: t.clientY };
    moveDot(p);
    return d;
  }
  /* The trackpad's position is read once per gesture, not on every move: reading
   * layout right after moving a dot forces the browser to lay out the page again. */
  let padRect = null;
  function moveDot(p) {
    if (!padRect) padRect = padEl.getBoundingClientRect();
    p.dot.style.transform = 'translate(' + (p.x - padRect.left) + 'px,' + (p.y - padRect.top) + 'px)';
  }
  function removeDot(p) { if (p.dot) p.dot.remove(); }

  // ===================================================================== click buttons
  /* Left/Right buttons inside the trackpad. Pressing one holds that mouse button
   * on the computer until the finger lifts, so a quick tap is a click and
   * holding Left while another finger moves on the trackpad drags. Touches that
   * start on a button never move the cursor. */
  const btns = { left: { count: 0, mods: null }, right: { count: 0, mods: null } };
  const btnTouches = new Map(); // touch id -> 'left' | 'right'
  const btnEl = (b) => document.querySelector('.pbtn[data-btn="' + b + '"]');
  function anyButtonHeld() { return btns.left.count > 0 || btns.right.count > 0; }

  function btnStart(t, el) {
    const b = el.dataset.btn;
    const s = btns[b];
    btnTouches.set(t.identifier, b);
    s.count++;
    if (s.count > 1) return; // a second finger on the same button
    stopInertia();
    flushPendingClick(); // a tap that just happened on the trackpad clicks first
    $('#padHint').classList.add('faded');
    el.classList.add('down');
    const g = pad.g;
    if (b === 'left' && g && g.mode === 'drag') {
      // A double-tap drag is running: the button takes it over instead of pressing twice.
      g.mode = 'move';
      padEl.classList.remove('dragging');
      s.mods = g.mods; g.mods = null;
    } else {
      s.mods = beginPointerMods();
    }
    if (!connected) flashOffline();
    send(['d', b]);
    haptic();
  }

  function btnEnd(id) {
    const b = btnTouches.get(id);
    if (!b) return;
    btnTouches.delete(id);
    const s = btns[b];
    s.count = Math.max(0, s.count - 1);
    if (s.count > 0) return;
    send(['u', b]);
    endPointerMods(s.mods);
    s.mods = null;
    btnEl(b).classList.remove('down');
  }

  function resetButtons() {
    // The computer has already released the buttons (connection lost): forget ours.
    btnTouches.clear();
    for (const b of ['left', 'right']) { btns[b].count = 0; btns[b].mods = null; btnEl(b).classList.remove('down'); }
  }

  // ===================================================================== touch routing
  /* Every touch is owned by the region it started in, so the trackpad and the
   * keyboard work at the same time with several fingers. */
  const owners = new Map(); // touch id -> 'pad' | 'key' | 'btn'
  const inOverlay = (el) => el && el.closest && el.closest('.overlay:not(.hidden), #bar');

  function endTouch(id) {
    const o = owners.get(id);
    owners.delete(id);
    if (o === 'pad') padEnd(id);
    else if (o === 'key') keyEnd(id);
    else if (o === 'btn') btnEnd(id);
  }
  function reconcile(e) {
    // iOS occasionally drops touchend (e.g. a system gesture): end stale touches.
    if (owners.size === 0) return;
    const live = new Set(Array.from(e.touches, (t) => t.identifier));
    for (const id of Array.from(owners.keys())) if (!live.has(id)) endTouch(id);
  }

  document.addEventListener('touchstart', (e) => {
    if (inOverlay(e.target)) return;
    e.preventDefault();
    reconcile(e);
    for (const t of e.changedTouches) {
      if (owners.has(t.identifier)) endTouch(t.identifier);
      const target = t.target;
      const keyEl = target.closest && target.closest('.key');
      const clickBtn = target.closest && target.closest('.pbtn');
      if (keyEl) { owners.set(t.identifier, 'key'); keyStart(t, keyEl); }
      else if (clickBtn) { owners.set(t.identifier, 'btn'); btnStart(t, clickBtn); }
      else if (target.closest && target.closest('#pad')) { owners.set(t.identifier, 'pad'); padStart(t); }
    }
  }, { passive: false });

  document.addEventListener('touchmove', (e) => {
    if (inOverlay(e.target) && !owners.size) return;
    e.preventDefault();
    const list = [];
    for (const t of e.changedTouches) if (owners.get(t.identifier) === 'pad') list.push(t);
    if (list.length) padMove(list);
  }, { passive: false });

  const onEnd = (e) => {
    let owned = false;
    for (const t of e.changedTouches) {
      if (owners.has(t.identifier)) { owned = true; endTouch(t.identifier); }
    }
    if (owned) e.preventDefault();
    reconcile(e);
  };
  document.addEventListener('touchend', onEnd, { passive: false });
  document.addEventListener('touchcancel', onEnd, { passive: false });

  // No pinch zoom, double-tap zoom, callouts or text selection.
  for (const ev of ['gesturestart', 'gesturechange', 'gestureend', 'dblclick', 'contextmenu']) {
    document.addEventListener(ev, (e) => { if (!inOverlay(e.target)) e.preventDefault(); }, { passive: false });
  }
  document.addEventListener('selectstart', (e) => {
    if (!(e.target.closest && e.target.closest('input, textarea'))) e.preventDefault();
  });

  function resetInputState() {
    // The computer releases everything when the connection drops; mirror that.
    for (const m of MODS) { mod[m].engaged = false; }
    stopInertia();
    if (pad.pending) { clearTimeout(pad.pending.timer); pad.pending = null; }
    if (pad.g) { clearTimeout(pad.g.holdTimer); if (pad.g.mode === 'drag') padEl.classList.remove('dragging'); pad.g.mode = 'none'; }
    resetButtons();
    renderKeys();
  }
  function releaseEverything() {
    for (const id of Array.from(owners.keys())) endTouch(id);
    for (const m of MODS) { mod[m].held = 0; mod[m].engaged = false; if (mod[m].state === 'latched') mod[m].state = 'off'; }
    fn.held = 0;
    send(['rel']);
    resetInputState();
  }

  // ===================================================================== settings UI
  const RANGES = ['sensitivity', 'acceleration', 'scroll_speed'];
  const CHECKS = ['natural_scroll', 'inertia', 'tap_to_click', 'haptics'];
  let saveTimer = 0, pendingSave = {};
  function queueSave(k, v) {
    pendingSave[k] = v;
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => { send(['set', pendingSave]); pendingSave = {}; }, 200);
  }
  function renderSettings() {
    for (const k of RANGES) {
      $('#s_' + k).value = settings[k];
      $('#o_' + k).textContent = Number(settings[k]).toFixed(1) + '×';
    }
    for (const k of CHECKS) $('#s_' + k).checked = !!settings[k];
    const about = $('#about');
    about.textContent = '';
    const rows = [];
    if (server) {
      rows.push(['Computer', server.computer + ' (' + ({ windows: 'Windows', macos: 'macOS', linux: 'Linux' }[server.os] || server.os) + ')']);
      rows.push(['This phone', server.name]);
    }
    rows.push(['Address', location.host + (location.hostname.endsWith('.local') ? ' (stable name)' : ' (IP address)')]);
    rows.push(['Encryption', 'end-to-end (X25519 + XSalsa20-Poly1305)' + (location.protocol === 'https:' ? ' inside HTTPS' : '')]);
    rows.push(['Latency', rtt != null ? rtt + ' ms' : '–']);
    for (const [k, v] of rows) {
      const dt = document.createElement('dt'); dt.textContent = k;
      const dd = document.createElement('dd'); dd.textContent = v;
      about.append(dt, dd);
    }
  }
  for (const k of RANGES) {
    $('#s_' + k).addEventListener('input', (e) => {
      settings[k] = parseFloat(e.target.value);
      $('#o_' + k).textContent = settings[k].toFixed(1) + '×';
      queueSave(k, settings[k]);
    });
  }
  for (const k of CHECKS) {
    $('#s_' + k).addEventListener('change', (e) => { settings[k] = e.target.checked; queueSave(k, settings[k]); });
  }
  $('#gear').addEventListener('click', () => { closeKeyboard(); releaseEverything(); renderSettings(); show('#settings'); });
  $('#settingsClose').addEventListener('click', () => hide('#settings'));
  $('#unpair').addEventListener('click', () => {
    if (!window.confirm('Unpair this phone? To use it again you will need a code from boardpad start.')) return;
    send(['forget']);
    clearCreds();
    hide('#settings');
    setTimeout(() => { if (ws) { const w = ws; ws = null; w.close(); } connected = false; showConnect('choices', 'This phone is unpaired.'); setStatus('bad', 'Not paired'); }, 150);
  });

  // ===================================================================== the phone's own keyboard
  /* An invisible text field brings up the phone's native keyboard. Whatever the
   * keyboard does to the field (keys, swipe words, autocorrect, emoji, IME
   * composition) is diffed against what was there before and replayed on the
   * computer as backspaces plus typed text. The field always starts with some
   * spaces, so backspace has something to delete even when "empty". */
  const typer = $('#typer');
  const PAD_TEXT = ' '.repeat(16);
  const SMART = { '‘': "'", '’': "'", '“': '"', '”': '"' }; // iOS smart punctuation -> what a keyboard types
  const HW_KEYS = {
    Escape: 'esc', Tab: 'tab', ArrowLeft: 'left', ArrowRight: 'right', ArrowUp: 'up', ArrowDown: 'down',
    Home: 'home', End: 'end', PageUp: 'pageup', PageDown: 'pagedown', Delete: 'delete', Insert: 'insert',
  };
  const segmenter = window.Intl && Intl.Segmenter ? new Intl.Segmenter() : null;
  const graphemes = (s) => (segmenter ? Array.from(segmenter.segment(s)).length : Array.from(s).length);
  let typed = PAD_TEXT, composing = false;

  /* What changed between two versions of the field: the removed and the added text. */
  function textDiff(a, b) {
    const n = Math.min(a.length, b.length);
    let p = 0;
    while (p < n && a.charCodeAt(p) === b.charCodeAt(p)) p++;
    if (p > 0 && /[\uD800-\uDBFF]/.test(a[p - 1])) p--; // never split a surrogate pair
    let s = 0;
    while (s < n - p && a.charCodeAt(a.length - 1 - s) === b.charCodeAt(b.length - 1 - s)) s++;
    if (s > 0 && /[\uDC00-\uDFFF]/.test(a[a.length - s])) s--;
    return { removed: a.slice(p, a.length - s), added: b.slice(p, b.length - s) };
  }

  function sendNamed(name) {
    engageHeld();
    send(['k', name, latchedMods()]);
  }

  /** Replay an edit of the field on the computer, with the strip's modifiers applied. */
  function typeOnComputer(deletes, added) {
    if (!connected) flashOffline();
    for (const m of MODS) if (mod[m].held > 0) mod[m].used = true;
    if (fn.held > 0) fn.used = true;
    const fnOn = isOn(fn);
    for (let i = 0; i < deletes; i++) sendNamed(fnOn ? 'delete' : 'backspace');
    if (SMART[added]) added = SMART[added];
    const command = ['ctrl', 'alt', 'meta'].some((m) => isOn(mod[m]));
    const shift = isOn(mod.shift);
    let buf = '';
    const flush = () => { if (buf) send(['t', buf]); buf = ''; };
    for (const c of added) {
      const named = c === '\n' || c === '\r' ? 'enter' : c === '\t' ? 'tab' : command && c === ' ' ? 'space' : null;
      if (named) { flush(); sendNamed(named); continue; }
      if (c < ' ' || c === '\x7f') continue;
      if (command) {
        // ctrl/alt/cmd + character = a shortcut: send the key, adding shift for capitals
        engageHeld();
        const lo = c.toLowerCase();
        const extra = latchedMods();
        const addShift = lo !== c && !extra.includes('shift') && !mod.shift.engaged;
        send(['k', lo, addShift ? extra.concat('shift') : extra]);
      } else {
        const up = c.toUpperCase();
        buf += shift && up.length === c.length ? up : c;
      }
    }
    flush();
    consumeLatched();
  }

  function resetTyper() {
    typed = PAD_TEXT;
    if (typer.value !== PAD_TEXT) typer.value = PAD_TEXT;
    try { typer.setSelectionRange(PAD_TEXT.length, PAD_TEXT.length); } catch (e) { /* not focused */ }
  }
  function syncTyper() {
    const v = typer.value;
    if (v !== typed) {
      const { removed, added } = textDiff(typed, v);
      typed = v;
      if (removed || added) typeOnComputer(graphemes(removed), added);
    }
    // Keep the field short, but never touch it mid-composition (Android keyboards, CJK input).
    if (!composing) resetTyper();
  }
  typer.addEventListener('input', syncTyper);
  typer.addEventListener('compositionstart', () => { composing = true; });
  typer.addEventListener('compositionend', () => {
    composing = false;
    setTimeout(() => { if (!composing) syncTyper(); }, 0); // some browsers send the last input after this
  });

  // A hardware keyboard paired with the phone/tablet: keys that never reach the field.
  typer.addEventListener('keydown', (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    const chord = e.ctrlKey || e.altKey || e.metaKey;
    let name = HW_KEYS[e.key] || (/^F([1-9]|1[0-2])$/.test(e.key) ? e.key.toLowerCase() : null);
    if (!name && (chord || e.shiftKey) && (e.key === 'Enter' || e.key === 'Backspace')) name = e.key.toLowerCase();
    if (!name && chord) {
      const m = /^(?:Key([A-Z])|Digit(\d))$/.exec(e.code || '');
      name = m ? (m[1] || m[2]).toLowerCase() : (e.key.length === 1 ? e.key.toLowerCase() : null);
    }
    if (!name) return;
    e.preventDefault();
    for (const m of MODS) if (mod[m].held > 0) mod[m].used = true;
    if (fn.held > 0) fn.used = true;
    engageHeld();
    const mods = latchedMods();
    const hw = { shift: e.shiftKey, ctrl: e.ctrlKey, alt: e.altKey, meta: e.metaKey };
    for (const m of MODS) if (hw[m] && !mods.includes(m) && !mod[m].engaged) mods.push(m);
    send(['k', name === 'backspace' && isOn(fn) ? 'delete' : name, mods]);
    consumeLatched();
  });

  const keyboardOpen = () => document.activeElement === typer;
  function openKeyboard() {
    resetTyper();
    try { typer.focus({ preventScroll: true }); } catch (e) { typer.focus(); }
    resetTyper();
  }
  function closeKeyboard() { if (keyboardOpen()) typer.blur(); }
  function onKeyboardChange() {
    const open = keyboardOpen();
    document.body.classList.toggle('typing', open);
    $('#kbdToggle').classList.toggle('on', open);
    $('#kbdToggle').setAttribute('aria-pressed', open ? 'true' : 'false');
    fitViewport();
    setTimeout(fitViewport, 300); // the keyboard animates in/out
  }
  typer.addEventListener('focus', onKeyboardChange);
  typer.addEventListener('blur', () => { if (composing) { composing = false; syncTyper(); } onKeyboardChange(); });
  // Keep the field focused when the toggle is pressed (Android moves focus to buttons).
  $('#kbdToggle').addEventListener('mousedown', (e) => e.preventDefault());
  $('#kbdToggle').addEventListener('click', () => { if (keyboardOpen()) closeKeyboard(); else openKeyboard(); });

  // ===================================================================== start
  async function boot() {
    buildKeyboard();
    const code = hashParams.get('p');
    const isNew = hashParams.get('new') === '1';
    creds = loadCreds();
    if (code) {
      history.replaceState(null, '', location.pathname); // the code is single-use; don't keep it around
      if (creds) storeCreds(creds);
    }
    // HTTPS pages: cache the app so it still opens (on the reconnect screen) when the computer is off.
    if (window.isSecureContext && 'serviceWorker' in navigator) {
      navigator.serviceWorker.register('/sw.js').catch(() => { /* e.g. untrusted certificate */ });
    }
    probe(location.origin, 3000).then((j) => {
      if (!j) return;
      info = Object.assign({}, j, info || {});
      if (!server) applyOsLabels(j.os);
    });
    if (code) {
      startPairing(P.normalizeCode(code));
    } else if (creds) {
      showConnect('connecting');
      if (isNew && !isStandalone) showTip(location.hostname.endsWith('.local') ? 'paired' : 'paired-ip');
      connect();
      armChoices(2500);
    } else {
      setStatus('bad', 'Not paired');
      showConnect('choices');
    }
    // Have the QR decoder ready, even if this address stops answering later.
    setTimeout(() => { loadJsQR().catch(() => { /* retried when needed */ }); }, 2000);
  }

  // A QR link opened in an already-open tab only changes the #fragment: handle it too.
  window.addEventListener('hashchange', () => {
    const code = new URLSearchParams(location.hash.slice(1)).get('p');
    if (!code) return;
    history.replaceState(null, '', location.pathname);
    if (creds) storeCreds(creds);
    startPairing(P.normalizeCode(code));
  });

  // test hook (harmless in production)
  window.__boardpad = { state: () => ({ connected, paired: !!creds, settings, mods: mod, fn, keyboard: keyboardOpen(), os: keysOs }) };

  boot();
})();
