// Drives the real phone-side protocol code (static/proto.js + tweetnacl) from Node.
// usage: node node_client.cjs <ws-url> <pairing-code>
// Prints one JSON line with the results.
const path = require('path');
const nacl = require(path.join(__dirname, '..', 'boardpad', 'static', 'nacl-fast.min.js'));
const P = require(path.join(__dirname, '..', 'boardpad', 'static', 'proto.js'))(nacl);

const [url, code] = process.argv.slice(2);

function session(mode, ident, opts, onOk) {
  return new Promise((resolve, reject) => {
    const hs = P.startHandshake(mode, ident, opts);
    const ws = new WebSocket(url);
    ws.binaryType = 'arraybuffer';
    let ch = null, out = { msgs: [] };
    ws.onopen = () => ws.send(JSON.stringify(hs.hello));
    ws.onmessage = async (ev) => {
      if (!ch) {
        const r = hs.complete(JSON.parse(ev.data));
        ch = r.channel; out.spk = r.spk;
        ws.send(ch.seal(mode === 'pair' ? ['pair', { ua: 'node test' }] : ['auth']));
        return;
      }
      const m = ch.open(ev.data);
      out.msgs.push(m);
      if (m[0] === 'ok') {
        await onOk((x) => ws.send(ch.seal(x)), out);
      }
      if (m[0] === 'p') ws.close(1000);
    };
    ws.onclose = (ev) => resolve(Object.assign(out, { closeCode: ev.code }));
    ws.onerror = (e) => { };
  });
}

(async () => {
  const ident = P.newIdentity();
  const res = {};
  // 1) pair with the code
  const a = await session('pair', ident, { code: code.toLowerCase().replace(/(....)/, '$1-') }, async (send) => {
    send(['m', 10.5, -4.25]);
    send(['k', 'é', []]);
    send(['k', 'tab', ['alt']]);
    send(['p', 42]);
  });
  res.pair = a.msgs.map((m) => m[0]);
  const id = a.msgs.find((m) => m[0] === 'paired')[1].id;
  // 2) reconnect with the stored identity, pinned server key
  const b = await session('conn', P.identityFromSecret(ident.secretKey), { id, spk: a.spk }, async (send) => {
    send(['c', 'right', 1]);
    send(['p', 7]);
  });
  res.conn = b.msgs.map((m) => m[0]);
  res.connName = b.msgs[0][1].name;
  // 3) a wrong pinned server key is refused client-side
  try {
    await new Promise((resolve, reject) => {
      const hs = P.startHandshake('conn', ident, { id, spk: new Uint8Array(32) });
      const ws = new WebSocket(url);
      ws.onopen = () => ws.send(JSON.stringify(hs.hello));
      ws.onmessage = (ev) => { try { hs.complete(JSON.parse(ev.data)); resolve(); } catch (e) { ws.close(); reject(e); } };
    });
    res.pinning = 'NOT ENFORCED';
  } catch (e) { res.pinning = e.message; }
  console.log(JSON.stringify(res));
})().catch((e) => { console.error(e); process.exit(1); });
