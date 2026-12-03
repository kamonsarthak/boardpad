/* boardpad wire protocol, the phone side. Mirror of boardpad/crypto.py.
 * Works in the browser (window.BoardpadProto) and in Node (module.exports). */
(function (root) {
  'use strict';

  function make(nacl) {
    const te = new TextEncoder();
    const td = new TextDecoder();
    const ALPHABET = '23456789ABCDEFGHJKMNPQRSTUVWXYZ';

    function b64e(u8) {
      let s = '';
      for (let i = 0; i < u8.length; i++) s += String.fromCharCode(u8[i]);
      return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
    }

    function b64d(str) {
      let s = String(str).replace(/-/g, '+').replace(/_/g, '/');
      while (s.length % 4) s += '=';
      const bin = atob(s);
      const u = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i);
      return u;
    }

    function concat() {
      let n = 0;
      for (const a of arguments) n += a.length;
      const out = new Uint8Array(n);
      let o = 0;
      for (const a of arguments) { out.set(a, o); o += a.length; }
      return out;
    }

    function equal(a, b) {
      if (a.length !== b.length) return false;
      let d = 0;
      for (let i = 0; i < a.length; i++) d |= a[i] ^ b[i];
      return d === 0;
    }

    function normalizeCode(s) {
      return Array.from(String(s || '').toUpperCase()).filter((c) => ALPHABET.includes(c)).join('');
    }

    function nonce(n) {
      const u = new Uint8Array(24);
      const lo = n >>> 0;
      const hi = Math.floor(n / 4294967296) >>> 0;
      u[0] = lo & 255; u[1] = (lo >>> 8) & 255; u[2] = (lo >>> 16) & 255; u[3] = lo >>> 24;
      u[4] = hi & 255; u[5] = (hi >>> 8) & 255; u[6] = (hi >>> 16) & 255; u[7] = hi >>> 24;
      return u;
    }

    function deriveKeys(mode, k1, k2, ce, se, cpk, spk, psk) {
      const h = nacl.hash(concat(te.encode('boardpad-v1/' + mode), k1, k2, ce, se, cpk, spk,
        new Uint8Array([psk.length]), psk));
      return [h.slice(0, 32), h.slice(32, 64)];
    }

    class Channel {
      constructor(sendKey, recvKey) {
        this.sk = sendKey; this.rk = recvKey; this.sn = 0; this.rn = 0;
      }
      seal(obj) {
        const ct = nacl.secretbox(te.encode(JSON.stringify(obj)), nonce(this.sn), this.sk);
        this.sn++;
        return ct;
      }
      open(buf) {
        const u = buf instanceof Uint8Array ? buf : new Uint8Array(buf);
        const pt = nacl.secretbox.open(u, nonce(this.rn), this.rk);
        if (!pt) throw new Error('decrypt-failed');
        this.rn++;
        return JSON.parse(td.decode(pt));
      }
    }

    /* mode 'pair': opts.code; mode 'conn': opts.id and opts.spk (the pinned server key). */
    function startHandshake(mode, ident, opts) {
      const eph = nacl.box.keyPair();
      const hello = { t: mode, v: 1, ce: b64e(eph.publicKey) };
      if (mode === 'pair') hello.pub = b64e(ident.publicKey);
      else hello.id = opts.id;
      return {
        hello,
        complete(reply) {
          if (!reply || reply.t !== 'hs' || reply.v !== 1) throw new Error('bad-handshake');
          const se = b64d(reply.se);
          const spk = b64d(reply.spk);
          if (se.length !== 32 || spk.length !== 32) throw new Error('bad-handshake');
          if (opts.spk && !equal(spk, opts.spk)) {
            const e = new Error('server-key-mismatch'); e.code = 'spk'; throw e;
          }
          const k1 = nacl.scalarMult(ident.secretKey, spk);
          const k2 = nacl.scalarMult(eph.secretKey, se);
          const psk = mode === 'pair' ? te.encode(normalizeCode(opts.code)) : new Uint8Array(0);
          const keys = deriveKeys(mode, k1, k2, eph.publicKey, se, ident.publicKey, spk, psk);
          return { channel: new Channel(keys[0], keys[1]), spk };
        },
      };
    }

    return {
      ALPHABET, b64e, b64d, equal, normalizeCode, startHandshake, Channel,
      newIdentity: () => nacl.box.keyPair(),
      identityFromSecret: (sk) => nacl.box.keyPair.fromSecretKey(sk),
    };
  }

  if (typeof module === 'object' && module.exports) module.exports = make;
  else root.BoardpadProto = make(root.nacl);
})(typeof self !== 'undefined' ? self : this);
