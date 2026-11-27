# BLE transport: trust and authentication

Status: **designed, not implemented.** The full spec (GATT layout, record format,
handshakes, bridge process, bandwidth handling, tests) is
[issue #3](https://github.com/JohnCHarrington/pypilot/issues/3); this note keeps the
trust decisions. Why authentication is done at the application layer:
[ADR-0001](adr/0001-ble-transport-application-layer-trust.md). Terms are defined in
[GLOSSARY.md](GLOSSARY.md).

## Scope

The BLE transport carries the **pypilot protocol** (`name=value`, `watch={...}`), the same
protocol TCP clients use on port 23322. Clients include native phone apps, browsers using Web
Bluetooth and embedded remotes (ESP32, nRF). Pilots may be headless (no LCD).

**Threats in scope:**
- a nearby boat connecting to or controlling this pilot by accident;
- this boat's client controlling a nearby pilot by accident;
- a deliberate attacker who can listen to, inject into or replay radio traffic, including during a
  trust request.

**Out of scope:** keeping values private for confidentiality's sake. Every message is encrypted
anyway, as a side effect of protecting its integrity.

TCP and the web UI are unchanged. The Wi-Fi password remains their perimeter.

## Requirements

1. **Every connection is authenticated.** There is no read-only or anonymous access.
2. **The pilot and client authenticate each other.** The pilot has a **pilot identity** (a P-256
   keypair). A client stores the pilot identity's public key when it becomes trusted, and refuses
   any pilot that can't prove it holds that identity.
3. **Each trusted client has its own key**, so trust can be revoked per client.
4. **Every pypilot protocol line is protected.** Authentication produces a session key, and every
   line is sent with AES-GCM and a counter, which prevents replay and injection.
5. **Crypto:** P-256 ECDH/ECDSA, HKDF and AES-GCM, via `cryptography` on the pilot. pypilot runs
   without the package; only the BLE transport is disabled (the same pattern `n2k.py` uses for
   `nmea2000`).

## Becoming a trusted client

1. A new client sends a **trust request** over BLE.
2. The pilot generates a 6-digit **trust code** and shows it on every connected trusted client, the
   web UI and the LCD (if fitted).
3. The user types the code into the **new client**. This is the only method; there is no
   approve-only route for screenless clients.
4. An ECDH exchange bound to the code (modelled on LE Secure Connections passkey entry) completes
   the request. Nothing is sent that would let the code be brute-forced offline. The client receives
   the pilot identity, and the pilot stores the client's key.

**The first client** is trusted through the web UI. Switch on Wi-Fi, open the web UI (protected
by the Wi-Fi password), and it shows the trust code. Wi-Fi can be switched off again afterwards.
Later clients can read the code from any trusted client, so Wi-Fi isn't needed.

**Limits on trust requests:**
- only one may be pending at a time;
- requests are rate-limited;
- a code expires after about 2 minutes;
- "Deny & ignore" blocks the requesting device for 1 hour.

Any trusted client may approve, deny or revoke. There is no admin role.

## Trust as pypilot values

These are ordinary pypilot values, so the web UI, LCD and BLE clients all just watch and set
them:
- the pending trust request and its trust code;
- the list of trusted clients (name, address, key fingerprint, last connected);
- revoking trust.

As a result, any TCP client on the LAN can see trust codes and revoke trust. That matches the LAN
being the perimeter.

The keys themselves are stored in a separate file that only root can read. They are never exposed
as values.

## Lifecycle

- **Revoke trust** removes one client. The others are unaffected.
- **Trust never expires.** The client list shows when each client last connected, so stale ones
  can be revoked by hand.
- **The pilot identity changes** (reflash, replacement Pi): clients refuse to connect and say the
  identity has changed, like SSH's host-key warning. There is deliberately no one-tap "accept new
  identity", because that would bring back accidental cross-boat control. Re-trust each client
  through Wi-Fi. Optionally, the pilot identity can be included in config backups so a restore
  keeps it.
