"""
Shared helpers for the BLE transport tests: an injected clock, a pilot (a
real in-process pypilot server with the BLE bridge on the in-memory link),
reference clients on that link and hand-made records.

The `pilot` fixture (tests/conftest.py) is a Pilot that trusts KEY.
"""
import asyncio

from cryptography.hazmat.primitives.asymmetric import ec

from ble import record
from ble.bridge import BLEBridge, JSONProperty
from ble.link import MemoryLink
from ble.reference_client import BLEClient
from ble.trust_store import TrustStore
from values import BooleanProperty


class Clock:
    '''advances by step every time it is read (fast startup), or only when told (step 0)'''

    def __init__(self, step=.05):
        self.t = 1000.0
        self.step = step

    def __call__(self):
        self.t += self.step
        return self.t


def new_key():
    return ec.generate_private_key(ec.SECP256R1())


KEY = new_key()  # the key of the client the `pilot` fixture trusts


class Pilot:
    '''a real server with values owned by a stand-in autopilot, and the BLE bridge on a memory link

    The stand-in owns ap.enabled and test.text (any string, set over TCP);
    a subclass registers others by overriding register_values.
    '''

    def __init__(self, real_server, trusted=()):
        self.real_server = real_server
        self.clock = Clock()
        self.link = MemoryLink(clock=self.clock)
        self.store_path = real_server.config_dir + 'ble_trust.json'
        store = TrustStore.load_or_create(self.store_path)
        self.identity = store.identity.public_key()
        for key in trusted:  # added directly, as an earlier trust request would have
            store.add_client(key.public_key(), name='phone', address='AA:BB:CC:DD:EE:FF', now=1.0)
        real_server.write_config({'ble.enabled': True})
        self.autopilot = real_server.pipe_client()
        self.register_values(self.autopilot)
        self.bridge = BLEBridge(real_server.pipe_client(), clock=self.clock, link=self.link)
        asyncio.run(self.bridge.setup())
        real_server.start()
        self.pump(lambda: self.link.is_open)  # the stored ble.enabled has settled
        self.clock.step = 0

    def register_values(self, owner):
        owner.register(BooleanProperty('ap.enabled', False))
        owner.register(JSONProperty('test.text', ''))

    def poll(self):
        self.autopilot.poll()
        asyncio.run(self.bridge.poll(0))

    def pump(self, until, *pollers, **kwargs):
        self.real_server.pump(until, self.poll, *pollers, **kwargs)

    def client(self, key, pilot_identity=None, mtu=23, wire=None, **kwargs):
        '''a reference client on a new in-memory connection; wire sees the packets it sends'''
        connection = self.link.connect(mtu=mtu, **kwargs)
        connection.wire = wire
        return BLEClient(connection, key, pilot_identity or self.identity)


class Lines:
    '''collects the pypilot protocol lines a BLE client receives'''

    def __init__(self, client):
        self.client = client
        self.lines = []

    def __call__(self):
        self.client.poll()
        while True:
            line = self.client.readline()
            if not line:
                return
            self.lines.append(line)


def connected(pilot, **kwargs):
    '''a reference client with KEY, once its session is established'''
    client = pilot.client(KEY, **kwargs)
    pilot.pump(lambda: client.established, client.poll)
    return client


def refused(pilot, client):
    '''the alert a client got, once both sides have closed'''
    pilot.pump(lambda: client.closed, client.poll)
    pilot.pump(lambda: not pilot.link.connections)  # the pilot closed its side too
    return client.alert


class RawConnection:
    '''a client end of the in-memory link that sends hand-made records'''

    def __init__(self, pilot, **kwargs):
        self.connection = pilot.link.connect(mtu=185, **kwargs)
        self.received = bytearray()
        self.connection.on_receive = self.received.extend
        self.connection.on_close = lambda: None

    def send(self, data):
        size = self.connection.mtu - 3
        for i in range(0, len(data), size):
            assert self.connection.send(data[i:i + size])

    def records(self):
        decoder = record.Decoder()
        decoder.feed(self.received)
        return [(t, body) for _head, t, _flags, body in decoder.records()]


def request_trust(pilot, key, name='new phone', **kwargs):
    '''a reference client making a trust request; returns once the pilot replied'''
    connection = pilot.link.connect(mtu=kwargs.pop('mtu', 185), **kwargs)
    client = BLEClient.request_trust(connection, key, name)
    pilot.pump(lambda: client.trust_pending or client.closed, client.poll)
    return client


def published_code(pilot):
    return pilot.bridge.trust.code.value


def wrong(code):
    '''a trust code that is not this one'''
    return f'{(int(code) + 1) % 10 ** 6:06d}'
