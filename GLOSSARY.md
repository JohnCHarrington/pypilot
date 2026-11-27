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
