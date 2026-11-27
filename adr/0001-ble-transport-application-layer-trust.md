---
status: accepted
---

# BLE transport authenticates at the application layer, not with Bluetooth pairing

The BLE transport has no perimeter like the LAN's Wi-Fi password. Anyone within range of the
marina could connect and disengage or steer the autopilot, by accident or on purpose. We
authenticate in pypilot's own protocol on top of BLE:

- every trusted client has its own key;
- the pilot has a pilot identity, and the client checks it, so each side proves itself to the other;
- a new client becomes trusted through an ECDH exchange bound to a trust code, modelled on BLE LE
  Secure Connections passkey entry;
- every pypilot protocol line is then sent with AES-GCM and a counter.

We do not rely on OS Bluetooth pairing.

## Considered options

- **OS pairing with passkey or numeric comparison.** Rejected. Headless pilots have no display, so
  they fall back to Just Works, which protects against nothing. iOS and Web Bluetooth apps cannot
  control pairing. A screenless ESP32 remote has no way to enter a passkey. Without pairing there
  is no link encryption either, which is why every message is protected by pypilot itself.
- **A fixed PIN or password in config.** Rejected. A neighbour who learns it once keeps access
  forever. It can be guessed by repeated attempts. It can't be revoked for one client.
- **Hashing the trust code during the trust request.** Rejected. Six digits can be brute-forced
  offline from a recording of the radio traffic.

## Consequences

- The pilot needs the `cryptography` package, using P-256, HKDF and AES-GCM. Those are the
  primitives that WebCrypto, iOS CryptoKit, Android and mbedTLS all have. pypilot still runs
  without the package; only the BLE transport is disabled.
- Every BLE client (app, browser or firmware) has to implement this protocol. It can't just use
  the operating system's Bluetooth settings.
