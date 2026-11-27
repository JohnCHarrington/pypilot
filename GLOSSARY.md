# pypilot

pypilot is an open-source marine autopilot. This glossary covers the language used for its
values, its clients and how they connect.

## Connecting to pypilot

**pypilot protocol**:
The line-based `name=value` / `watch={...}` exchange that every client uses to read, watch and
set pypilot values. It is the same whatever carries it.
_Avoid_: TCP protocol, web protocol, control protocol

**Transport**:
A way of carrying the pypilot protocol between a client and the server, such as TCP or BLE.
_Avoid_: interface, link, channel

**BLE transport**:
The Transport that carries the pypilot protocol over Bluetooth Low Energy. Unlike TCP, it has no
perimeter of its own (no LAN password), so it must authenticate clients itself.
_Avoid_: BLE interface, Bluetooth bridge

## Trust

**Trusted client**:
A client that holds its own key recognised by this pilot, and the pilot's public key in return.
Only trusted clients may use the BLE transport.
_Avoid_: enrolled client, paired device, authorised client

**Pilot identity**:
The pilot's own keypair, which lets a trusted client tell its pilot apart from any other pypilot
in range.
_Avoid_: pilot key, server certificate

**Trust request**:
A new client's request to become a trusted client of a pilot. Only one may be pending at a time,
and it expires if not completed.
_Avoid_: enrolment, pairing request

**Trust code**:
The short code shown on trusted clients, the web UI and the LCD while a trust request is pending.
It is typed into the new client to complete the request.
_Avoid_: PIN, passkey, pairing code

**Revoke trust**:
Removing one trusted client so it can no longer connect, without affecting the others. Any trusted
client may revoke any other.
_Avoid_: unpair, forget, unlink

**Pairing**:
Operating-system Bluetooth pairing and bonding only. It is not how pypilot decides who to trust.
_Avoid_: using it to mean becoming a trusted client
