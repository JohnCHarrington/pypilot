"""BLE transport: the pypilot protocol over Bluetooth LE for trusted clients.

Modules:
  bridge            the BLE bridge process and the ble.* values it owns
  access            ble.trust.clients, ble.sessions and ble.trust.revoke
  trust_store       the pilot identity and trusted clients, on disk
  link              the BLE link interface (the test seam) and its in-memory pair
  record            records over the byte stream, AES-GCM, alerts (RecordChannel)
  crypto            the P-256 / SHA-256 / HKDF primitives
  handshake         the handshakes as pure state machines, pilot and client
  trust             the trust request exchange as pure state machines, pilot and client
  trust_manager     pending trust requests, trust codes and the ble.trust.* values
  session           one per BLE connection on the pilot, with its own server connection
  reference_client  the Python reference client library
  client_store      the reference client's key and trusted pilots, per user
  client_link       the client side of the link interface, and its in-memory one
  bleak_link        the bleak client link (laptops)
  cli               pypilot_ble, the command-line tool
"""
