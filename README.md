# boardpad

Turn your phone or tablet into a **trackpad and keyboard** for your computer, over your local Wi-Fi. No app store and no cloud: a small Python server runs on the computer, and the phone uses a web page you can add to the Home Screen. All traffic is end-to-end encrypted.

**Tested on Windows 11 with Android and iOS phones.** macOS and Linux support is included but **untested**.

## Install

Needs Python 3.9 or newer on the computer.

```
pip install boardpad          # or, isolated:  pipx install boardpad
```

From a clone of the repository:

```
git clone https://github.com/kamonsarthak/boardpad
cd boardpad
pip install .
```

This puts a `boardpad` command on your PATH. On Windows it goes into Python's `Scripts` folder, which must be on PATH (the python.org installer offers this). Then run `boardpad doctor` once to check permissions, network and firewall.

## Quick start

1. On the computer: `boardpad register phone`. A QR code appears with a short code under it.
2. On the phone (same Wi-Fi): point the **camera** at the QR code and open the link. The page pairs by itself. You can also tap **Enter code** and type the code.
3. Recommended: add it to the Home Screen for a full-screen app. In Safari tap **Share › Add to Home Screen**; in Chrome tap **⋮ › Add to Home screen**.
4. Next time: run `boardpad start` and open the icon.

## Commands

| Command | What it does |
|---|---|
| `boardpad register [NAME]` | Pair a new phone (default name `phone`) with a QR code and a one-time code, then keep serving it. Re-using a name replaces that phone's old key. |
| `boardpad start` | Serve your paired phones. Also shows a **reconnect QR and code** (see below); `--no-code` turns that off. |
| `boardpad list` | Show paired phones: name, id, when paired, last seen and from which address. |
| `boardpad remove NAME\|ID` (or `--all`) | Revoke a phone. If it is connected, it is disconnected within a second. |
| `boardpad settings [NAME] --sensitivity 2.5 --acceleration 1.2 --scroll-speed 1 --natural/--no-natural` | Show or change pointer settings. Connected phones get the change immediately. |
| `boardpad doctor` | Check the OS, input library, permissions, network profile, firewall hints and the `.local` name. |

Options shared by `register` and `start`:
- `--port N` (remembered)
- `--https` / `--http` (remembered; see Security)
- `--expires SECONDS` (code lifetime, default 300)
- `--qr-image` (also opens the QR as an image)
- `--dry-run` (logs input events instead of performing them)

While the server runs, **press Enter in the terminal for a new code**.

## Using it

**Layout:** the trackpad fills the screen, with a slim strip of computer keys under it. When you type, your phone's own keyboard opens below the strip, so the order is trackpad, computer keys, phone keyboard. The screen adjusts itself to any phone or tablet, portrait or landscape, including notches, rounded corners, the home indicator, browser bars and the phone's keyboard. The page never scrolls or zooms.

**Trackpad:** one finger moves · tap = left click · double tap = double click · **double-tap and hold** = drag · two-finger tap = right click · two-finger drag = scroll (with inertia) · three-finger tap = middle click.

**Left / Right buttons** along the bottom edge of the trackpad work like laptop buttons. Tap to click, or **hold Left and move another finger** to drag. A finger on a button never moves the cursor, and taps on the trackpad are ignored while a button is held.

**Keyboard:** tap **⌨** to bring up your phone's own keyboard (tap it again to close it). Everything it types goes to the computer: letters, symbols, emoji, swipe typing, suggestions, autocorrections and other languages' input methods. Backspace and return work as usual. A hardware keyboard paired with the phone or tablet works too, including arrows, esc and shortcuts.

**Computer keys:** the strip between the trackpad and the phone's keyboard holds the keys a phone keyboard doesn't have, laid out like the computer's own keyboard:
- Windows: `esc` `tab` `⇧` `ctrl` `win` `alt` `fn` and the arrows.
- Mac: `esc` `tab` `⇧` `fn` `⌃` control `⌥` option `⌘` command and the arrows.
- Linux: like Windows, with `❖` for the Super key.

How the keys behave:
- **Modifiers** (shift, ctrl, alt, win/⌘): *tap* = applies to the next key, letter or click · *double-tap* = lock · *hold* = held while your finger stays down, so you can hold ⌘ and type `c` on the phone's keyboard, hold alt and tap tab, or hold shift and click.
- A *long press* on win/⌘ or alt by itself sends that key alone.
- **fn** shows a row of F1–F12, turns the arrows into Home / PgUp / PgDn / End, and turns the phone keyboard's backspace into Delete.
- The arrows repeat while held.
- The trackpad and the keys work at the same time with several fingers.

**⚙ Settings:** pointer speed, acceleration, scroll speed, natural scrolling, inertia, tap-to-click and haptic ticks (iOS 18+). They are stored on the computer, per phone.

### Reconnecting: Scan QR or Enter code

The app never opens to a blank page. While it connects it shows a short "Connecting…" screen. If there's no working connection, it shows exactly two options:

- **Scan QR:** scan the QR shown by `boardpad start` (or `register`).
  - **HTTPS pages** use the **live camera**.
  - **Plain HTTP pages** can't: phone browsers only allow the camera on secure pages. Instead, Scan QR opens the camera to **take a photo** of the QR, which is decoded on the phone.
  - Only QR codes that point to a local boardpad address are accepted.
- **Enter code:** type the 8-character code shown under the QR. Each code works **once**, **expires** (5 minutes by default) and is disabled after **5 wrong tries**; press Enter in the terminal for a new one. Repeated failures from one address are also rate-limited.

If the phone is still paired with that computer, it simply reconnects with its own key and the code stays unused. Otherwise it pairs again, keeping its previous name if it remembers one.

### When the computer's IP address changes

boardpad handles this in three ways:
1. **Stable name:** the computer announces `boardpad-xxxx.local` with mDNS/Bonjour. Right after pairing, the phone switches to that name when the network allows it. An IP change then makes no difference at all.
2. **The code knows the address:** the last 2 characters of every code encode the last number of the computer's IPv4 address. If the old address stops answering, **Enter code** finds the computer at its new address on the same network and reconnects.
3. **New QR:** when the address changes, the terminal prints a new QR and code by itself.

A Home Screen icon saved with an **IP address** keeps pointing at the old address. After an IP change, the app reconnects while it is open. To fix the icon, open the new address in the browser and add it to the Home Screen again. A fixed IP for the computer in your router avoids this.

### When the computer is off: the honest limits

| Situation | What you see |
|---|---|
| App already open, computer goes away | "Can't reach your computer" with Scan QR / Enter code; it reconnects by itself when the computer is back. |
| **HTTPS mode**, app opened while the computer is off | The app still opens from its offline copy (service worker) on the reconnect screen. |
| **Plain HTTP** (default), app opened while the computer is off | **The page cannot load at all.** The browser shows its own error, because browsers only allow offline copies on secure pages. Start `boardpad start`, then reopen. iOS often keeps a recently used Home Screen app in memory; in that case you get the reconnect screen instead. |

## Permissions per OS

| OS | Status | Input library | What you must allow |
|---|---|---|---|
| **Windows 10/11** | tested on Windows 11 | native `SendInput` (no extra package) | Allow Python on **Private** networks when the firewall asks. The Wi-Fi must use the *Private* network profile, because *Public* blocks incoming connections. Windows blocks input into windows running as Administrator (Task Manager, installers, UAC) unless boardpad runs elevated. The lock screen and Ctrl+Alt+Del can never be controlled. |
| **macOS** | untested | `pynput` (Quartz events) | **System Settings › Privacy & Security › Accessibility**: enable the terminal app you run boardpad from, then restart it. Allow incoming connections and Local Network access if asked. |
| **Linux** | untested | `pynput` (X11/XTest) | X11 sessions only: **Wayland does not allow input injection**, so log in with an "Xorg" session. |

Phones: iOS Safari and Android Chrome were tested. Other modern mobile browsers should work.

## Security

boardpad controls your computer, so it assumes anyone else on your Wi-Fi might be hostile.

- **Pairing codes** are one-time, expire, and are disabled after 5 wrong tries. In QR links the code sits after `#`, so the browser never sends it over the network.
- **Each phone has its own secret.** During pairing the phone generates an X25519 key pair. Only the public key is stored on the computer, and `boardpad remove` revokes it immediately.
- **Every connection is authenticated and encrypted end to end**, even over plain HTTP.
  - The handshake is Noise-style: static X25519 keys prove both identities, and fresh ephemeral keys give forward secrecy. The pairing code is mixed in too, so it can't be guessed from captured Wi-Fi traffic.
  - Messages use XSalsa20-Poly1305 (tweetnacl on the phone, libsodium on the computer) and are numbered, so replayed, reordered or altered messages end the connection.
  - The phone pins the computer's key.
- **Unpaired connections are rejected** before anything reaches the mouse or keyboard. The handshake has a timeout, and failures are rate-limited per address.
- **Local network only:** connections from non-private addresses are refused. Unknown `Host` headers are refused (blocks DNS rebinding), and so are WebSockets from foreign web origins. The page has a strict CSP and can't be framed.
- When a phone disconnects, every key and button it held is released.

**The risk of plain HTTP (the default).** People passively listening on the Wi-Fi learn nothing useful. An *active* attacker on your network (ARP/DNS spoofing) could swap the page's JavaScript while it loads and see what you type on the phone. They still can't connect to your computer without a paired phone's key. On your own home network the risk is low; on shared or public Wi-Fi, use HTTPS mode.

**HTTPS mode** (`boardpad start --https`, remembered; `--http` switches back): boardpad creates a local certificate authority and serves the page over TLS, with the same end-to-end encryption inside. HTTPS also enables the live camera for Scan QR and the offline copy.

To trust it on an **iPhone**:
1. Open `https://<computer-ip>:8765/boardpad-ca.crt` in Safari, accept the warning, then tap **Allow**.
2. Go to Settings › General › VPN & Device Management › *boardpad local CA* › **Install**.
3. Go to Settings › General › About › Certificate Trust Settings and turn on **boardpad local CA**.

On **Android**: Settings › Security › Encryption & credentials › Install a certificate › CA certificate. The exact menu path varies by phone.

The CA private key stays in boardpad's config folder. Anyone who has it could impersonate websites to your phone, so remove the certificate from the phone when you stop using boardpad.

**iOS quirks handled:**
- Home Screen apps don't share storage with Safari. The pairing also lives in the page address after `#`, which iOS copies into the icon. If it is ever lost, use Enter code.
- WebCrypto isn't available on HTTP pages, so the page bundles tweetnacl.
- The screen can auto-lock (Wake Lock needs HTTPS); the connection comes back by itself after unlocking.
- Haptic ticks use an iOS 18 trick and are best effort.

## Files

The config folder is `%APPDATA%\boardpad` on Windows, `~/Library/Application Support/boardpad` on macOS and `~/.config/boardpad` on Linux. Override it with `BOARDPAD_HOME`.
- `config.json`: the computer's private identity key, port, mDNS name and HTTPS flag. Keep it private; deleting it resets boardpad and every phone must pair again.
- `devices.json`: paired phones (public keys only) and their settings.
- `ca.*`, `server.*`: HTTPS mode only. Private keys; keep them private.

None of these live in the repository.

## Troubleshooting

- **The phone can't connect, or the page doesn't load.**
  - Is `boardpad start` running, and is the phone on the same Wi-Fi? Guest networks and "AP/client isolation" block phone-to-computer traffic.
  - On Windows, set the Wi-Fi to *Private* and allow Python through the firewall. To add a rule by hand, use an Administrator PowerShell:
    `New-NetFirewallRule -DisplayName boardpad -Direction Inbound -Protocol TCP -LocalPort 8765 -Profile Private -Action Allow`
  - `boardpad doctor` shows the network profile and addresses.
- **"Wrong code" / "code disabled" / "expired":** press Enter in the boardpad terminal for a new code.
- **The Home Screen icon stopped working after a router or IP change:** start boardpad, open the app or the browser, and use Enter code. Then add the new address to the Home Screen again (see above).
- **Scan QR says "No QR code found":** hold the phone closer, straight on, and avoid glare. Or use Enter code.
- **The cursor sometimes freezes for a moment, then catches up.** That is Wi-Fi holding packets back briefly. boardpad already works around it:
  - On Windows, it puts Wi-Fi in *media streaming mode* while a phone is connected (no background network scans, the same thing game-streaming apps do). Windows turns this off again when boardpad stops.
  - Movement that arrives late is replayed smoothly instead of as one jump. This adds at most 50 ms, and only right after a hiccup.
  - The terminal says when it happens: *Wi-Fi hiccups from 'iPhone': 3 in the last minute, up to 140 ms late*.

  If you still see it often: on battery, Windows saves power on Wi-Fi (*Edit power plan › Change advanced power settings › Wireless Adapter Settings › Power Saving Mode › On battery: Maximum Performance*). Use 5 GHz Wi-Fi rather than 2.4 GHz, and a Bluetooth headset or mouse on the laptop can also cause it.
- **Port busy:** `boardpad start --port 8780` (remembered).
- **Nothing happens on macOS:** grant Accessibility (see above) and restart the terminal.
- **Admin windows ignore input (Windows):** run boardpad from an Administrator terminal.
- **Test without moving anything:** `boardpad start --dry-run` logs events instead of performing them.

## Development

```
pip install -e ".[test]"
pytest        # unit, server, CLI, JS-interop (needs Node) and browser UI/layout/reconnect tests (need Chrome or Edge)
BOARDPAD_REAL_INPUT=1 pytest tests/test_windows_input.py   # really moves the mouse / types into a test window (Windows)
python tools/make_icons.py                                 # regenerate the Home Screen icons
```

The phone app is plain HTML/CSS/JS in `boardpad/static/`, with no build step; `proto.js` mirrors `boardpad/crypto.py`.

## License and credits

MIT © 2026 kamonsarthak. See [LICENSE](LICENSE).

Bundled, unmodified third-party files:
- [tweetnacl-js](https://github.com/dchest/tweetnacl-js) 1.0.3 (`nacl-fast.min.js`, public domain), SHA-256 `3ec535c004aeeb225785d8e93fb33bf99f52e399bd7dfc01969b5629baea5131`
- [jsQR](https://github.com/cozmo/jsQR) 1.4.0 (`jsQR.js`, Apache-2.0, see `boardpad/static/jsQR-LICENSE.txt`), SHA-256 `bc40c8a15196236b2314db0856f72ca0b49980cd5413b8c852a7349f5fee0859`
