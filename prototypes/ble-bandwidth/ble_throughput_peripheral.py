#!/usr/bin/env python3
# THROWAWAY PROTOTYPE - delete once the BLE transport spec has its numbers.
#
# Minimal BlueZ GATT peripheral that measures how many bytes/s of notifications
# this pilot's Bluetooth hardware can actually push to a phone or browser.
# Pair it with ble_throughput.html (Web Bluetooth) to see the received rate.
#
#   sudo apt install python3-pip && pip3 install dbus-next
#   sudo python3 ble_throughput_peripheral.py              # AcquireNotify (socket) mode
#   sudo python3 ble_throughput_peripheral.py --signal --rate 8000
#
# Modes:
#   default   BlueZ AcquireNotify: notifications are written to a SEQPACKET socket.
#             The socket blocks when BlueZ's queue is full, so the peripheral sends
#             as fast as the link allows - this measures the ceiling, and is the
#             backpressure signal the real transport would use.
#   --signal  Classic D-Bus PropertiesChanged notifications, paced at --rate bytes/s.
#             No backpressure; use it to see whether D-Bus itself is the bottleneck.
#
# The client starts a burst by writing "burst <seconds>" to the control characteristic.
# Every notification starts with a 4-byte little-endian sequence number; the last one
# of a burst has sequence 0xFFFFFFFF followed by the count sent, so the client can
# report losses.

import argparse
import asyncio
import os
import socket
import struct
import time

from dbus_next import BusType, Variant
from dbus_next.aio import MessageBus
from dbus_next.service import PropertyAccess, ServiceInterface, dbus_property, method

# Made-up UUIDs for this prototype only.
SERVICE_UUID = '7a1d0000-5c2b-4f6e-9a3d-1b2c3d4e5f60'
TX_UUID = '7a1d0001-5c2b-4f6e-9a3d-1b2c3d4e5f60'
CTRL_UUID = '7a1d0002-5c2b-4f6e-9a3d-1b2c3d4e5f60'

APP_PATH = '/org/pypilot/blebench'
SERVICE_PATH = APP_PATH + '/service0'
TX_PATH = SERVICE_PATH + '/char0'
CTRL_PATH = SERVICE_PATH + '/char1'
ADV_PATH = APP_PATH + '/adv0'

END_SEQ = 0xFFFFFFFF


class Advertisement(ServiceInterface):
    def __init__(self, name):
        super().__init__('org.bluez.LEAdvertisement1')
        self.name = name

    @dbus_property(access=PropertyAccess.READ)
    def Type(self) -> 's':
        return 'peripheral'

    @dbus_property(access=PropertyAccess.READ)
    def ServiceUUIDs(self) -> 'as':
        return [SERVICE_UUID]

    @dbus_property(access=PropertyAccess.READ)
    def LocalName(self) -> 's':
        return self.name

    @method()
    def Release(self):
        print('advertisement released')


class Service(ServiceInterface):
    def __init__(self):
        super().__init__('org.bluez.GattService1')

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> 's':
        return SERVICE_UUID

    @dbus_property(access=PropertyAccess.READ)
    def Primary(self) -> 'b':
        return True


class TxCharacteristic(ServiceInterface):
    """Notify-only characteristic carrying the test stream."""

    def __init__(self, use_acquire):
        super().__init__('org.bluez.GattCharacteristic1')
        self.use_acquire = use_acquire
        self.sock = None       # our end of the AcquireNotify socket
        self.mtu = 23
        self.notifying = False
        self._value = b''

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> 's':
        return TX_UUID

    @dbus_property(access=PropertyAccess.READ)
    def Service(self) -> 'o':
        return SERVICE_PATH

    @dbus_property(access=PropertyAccess.READ)
    def Flags(self) -> 'as':
        return ['notify']

    @dbus_property(access=PropertyAccess.READ)
    def Value(self) -> 'ay':
        return self._value

    @method()
    def StartNotify(self):
        self.notifying = True
        print('StartNotify')

    @method()
    def StopNotify(self):
        self.notifying = False
        print('StopNotify')

    def close_socket(self):
        if self.sock:
            self.sock.close()
            self.sock = None

    def ready(self):
        return self.sock is not None if self.use_acquire else self.notifying

    async def send(self, packet):
        """Send one notification. Returns False if the client went away."""
        if not self.use_acquire:
            self._value = packet
            self.emit_properties_changed({'Value': packet})
            return self.notifying
        loop = asyncio.get_running_loop()
        while True:
            try:
                self.sock.send(packet)
                return True
            except BlockingIOError:
                fut = loop.create_future()
                fd = self.sock.fileno()
                loop.add_writer(fd, lambda: fut.done() or fut.set_result(None))
                try:
                    await fut
                finally:
                    loop.remove_writer(fd)
            except (BrokenPipeError, ConnectionResetError, OSError):
                print('client unsubscribed')
                self.close_socket()
                return False


class TxAcquireCharacteristic(TxCharacteristic):
    """Adds AcquireNotify. BlueZ only uses it when NotifyAcquired exists, so the
    signal mode uses the plain TxCharacteristic, which doesn't have it."""

    @dbus_property(access=PropertyAccess.READ)
    def NotifyAcquired(self) -> 'b':
        return self.sock is not None

    @method()
    def AcquireNotify(self, options: 'a{sv}') -> 'hq':
        self.close_socket()
        self.mtu = options['mtu'].value if 'mtu' in options else 23
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        ours.setblocking(False)
        self.sock = ours
        # keep BlueZ's end open until the reply carrying it has gone out
        asyncio.get_running_loop().call_later(1, theirs.close)
        print('AcquireNotify: mtu %d' % self.mtu)
        return [theirs.fileno(), self.mtu]


class CtrlCharacteristic(ServiceInterface):
    def __init__(self, bench):
        super().__init__('org.bluez.GattCharacteristic1')
        self.bench = bench

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> 's':
        return CTRL_UUID

    @dbus_property(access=PropertyAccess.READ)
    def Service(self) -> 'o':
        return SERVICE_PATH

    @dbus_property(access=PropertyAccess.READ)
    def Flags(self) -> 'as':
        return ['write', 'write-without-response']

    @method()
    def WriteValue(self, value: 'ay', options: 'a{sv}'):
        if 'mtu' in options:
            self.bench.client_mtu = options['mtu'].value
        words = bytes(value).decode(errors='replace').split()
        if words and words[0] == 'burst':
            seconds = float(words[1]) if len(words) > 1 else 10
            asyncio.get_running_loop().create_task(self.bench.burst(seconds))


class Bench:
    def __init__(self, tx, rate):
        self.tx = tx
        self.rate = rate
        self.client_mtu = None
        self.running = False

    async def burst(self, seconds):
        if self.running or not self.tx.ready():
            print('burst ignored: %s' % ('already running' if self.running else 'client not subscribed'))
            return
        self.running = True
        mtu = self.tx.mtu if self.tx.use_acquire else (self.client_mtu or 23)
        size = max(mtu - 3, 8)
        filler = os.urandom(size)
        print('burst %.0f s, %d-byte notifications (mtu %d)' % (seconds, size, mtu))
        seq, sent, t0 = 0, 0, time.monotonic()
        next_t = t0
        try:
            while time.monotonic() - t0 < seconds:
                packet = struct.pack('<I', seq) + filler[4:size]
                if not await self.tx.send(packet):
                    return
                seq += 1
                sent += len(packet)
                if not self.tx.use_acquire:  # pace, there's no backpressure
                    next_t += len(packet) / self.rate
                    delay = next_t - time.monotonic()
                    if delay > 0:
                        await asyncio.sleep(delay)
            await self.tx.send(struct.pack('<II', END_SEQ, seq))
            dt = time.monotonic() - t0
            print('burst done: %d notifications, %d bytes, %.0f bytes/s accepted by BlueZ'
                  % (seq, sent, sent / dt))
        finally:
            self.running = False


async def main():
    p = argparse.ArgumentParser()
    p.add_argument('--adapter', default='hci0')
    p.add_argument('--name', default='pypilot-blebench')
    p.add_argument('--signal', action='store_true', help='use PropertiesChanged instead of AcquireNotify')
    p.add_argument('--rate', type=float, default=8000, help='bytes/s to pace at in --signal mode')
    args = p.parse_args()

    bus = await MessageBus(bus_type=BusType.SYSTEM, negotiate_unix_fd=True).connect()

    tx = TxCharacteristic(False) if args.signal else TxAcquireCharacteristic(True)
    bench = Bench(tx, args.rate)
    bus.export(SERVICE_PATH, Service())
    bus.export(TX_PATH, tx)
    bus.export(CTRL_PATH, CtrlCharacteristic(bench))
    bus.export(ADV_PATH, Advertisement(args.name))

    adapter_path = '/org/bluez/' + args.adapter
    adapter = bus.get_proxy_object('org.bluez', adapter_path,
                                   await bus.introspect('org.bluez', adapter_path))
    props = adapter.get_interface('org.freedesktop.DBus.Properties')
    await props.call_set('org.bluez.Adapter1', 'Powered', Variant('b', True))

    # dbus-next answers org.freedesktop.DBus.ObjectManager.GetManagedObjects on
    # APP_PATH with the objects exported under it, which is what BlueZ asks for.
    await adapter.get_interface('org.bluez.GattManager1').call_register_application(APP_PATH, {})
    await adapter.get_interface('org.bluez.LEAdvertisingManager1').call_register_advertisement(ADV_PATH, {})
    print('advertising as %r (%s mode); open ble_throughput.html and press Connect'
          % (args.name, 'signal' if args.signal else 'AcquireNotify'))
    await asyncio.get_running_loop().create_future()  # run forever


if __name__ == '__main__':
    asyncio.run(main())
