"""The bleak implementation of the client link (client_link.ClientLink).

Thin on purpose: it is not tested automatically (no Bluetooth in CI), only
by the manual hardware checklist. bleak is asyncio; it runs on an event loop
in a background thread, and the link.Connection methods are called from the
tool's thread: send() queues a packet for an ordered writer task, notified
packets wait in a deque until poll() delivers them.

GATT (spec #3): RX write-without-response client to pilot, TX notify pilot
to client, both on the pypilot service; the scan response's service data
holds the first 4 bytes of the pilot identity fingerprint.
"""
import asyncio
import collections
import threading
import time

from bleak import BleakClient, BleakScanner

from .client_link import FINGERPRINT_PREFIX, Advertisement
from .link import MIN_MTU, payload_size

SERVICE_UUID = 'be508a6e-b8bc-404c-bb7a-413894ede7e2'
RX_UUID = 'be508a6e-0001-404c-bb7a-413894ede7e2'
TX_UUID = 'be508a6e-0002-404c-bb7a-413894ede7e2'
INFO_UUID = 'be508a6e-0003-404c-bb7a-413894ede7e2'

MAX_PENDING_WRITES = 8  # beyond this send() reports backpressure
CONNECT_TIMEOUT = 20

_CLOSE = object()


class BleakLink:
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.connections = []

    def _run(self, coroutine, timeout=None):
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop).result(timeout)

    def scan(self, timeout=5):
        try:
            found = self._run(BleakScanner.discover(timeout=timeout, return_adv=True,
                                                    service_uuids=[SERVICE_UUID]), timeout + 5)
        except Exception as e:
            raise ConnectionError(f'Bluetooth scan failed: {e}') from e
        adverts = []
        for device, adv in found.values():
            data = adv.service_data.get(SERVICE_UUID)
            prefix = bytes(data[:FINGERPRINT_PREFIX]) if data and len(data) >= FINGERPRINT_PREFIX else None
            adverts.append(Advertisement(device.address, adv.local_name or device.name, prefix))
        return adverts

    def connect(self, address, mtu=None):
        connection = BleakConnection(self.loop, address)
        try:
            self._run(connection.start(), CONNECT_TIMEOUT + 5)
        except Exception as e:
            raise ConnectionError(str(e) or type(e).__name__) from e
        self.connections.append(connection)
        return connection

    def wait(self, timeout):
        time.sleep(timeout)

    def close(self):
        for connection in self.connections:
            connection.close()
        for connection in self.connections:
            try:
                self._run(connection.stopped(), 5)
            except Exception:
                pass
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(2)


class BleakConnection:
    '''the client end of one BLE connection (the link.Connection shape)'''

    def __init__(self, loop, address):
        self.loop = loop
        self.address = address
        self.mtu = MIN_MTU
        self.closed = False
        self.on_receive = lambda data: None
        self.on_close = lambda: None
        self.inbox = collections.deque()
        self.pending = 0
        self.lock = threading.Lock()
        self.client = BleakClient(address, disconnected_callback=lambda client: self.inbox.append(_CLOSE),
                                  timeout=CONNECT_TIMEOUT)

    async def start(self):
        self.writes = asyncio.Queue()
        await self.client.connect()
        self.mtu = max(MIN_MTU, self.client.mtu_size)
        await self.client.start_notify(TX_UUID, lambda char, data: self.inbox.append(bytes(data)))
        self.writer = asyncio.ensure_future(self._write())

    async def _write(self):
        try:
            while True:
                packet = await self.writes.get()
                if packet is _CLOSE:
                    break
                await self.client.write_gatt_char(RX_UUID, packet, response=False)
                with self.lock:
                    self.pending -= 1
        finally:
            await self.client.disconnect()

    async def stopped(self):
        await self.writer

    def send(self, packet):
        if len(packet) > payload_size(self.mtu):
            raise ValueError(f'packet of {len(packet)} bytes exceeds MTU {self.mtu} - 3')
        if self.closed:
            return False
        with self.lock:
            if self.pending >= MAX_PENDING_WRITES:
                return False
            self.pending += 1
        self.loop.call_soon_threadsafe(self.writes.put_nowait, bytes(packet))
        return True

    def close(self):
        if not self.closed:
            self.closed = True
            self.loop.call_soon_threadsafe(self.writes.put_nowait, _CLOSE)

    def poll(self):
        while self.inbox and not self.closed:
            item = self.inbox.popleft()
            if item is _CLOSE:
                self.closed = True
                self.on_close()
                return
            self.on_receive(item)
