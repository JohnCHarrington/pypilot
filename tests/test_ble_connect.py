"""
A trusted client connecting over the BLE transport: the reference client on
the in-memory link, through the real bridge code, to a real in-process
pypilot server.
"""
import asyncio

import pytest

pytest.importorskip('cryptography')

from cryptography.hazmat.primitives.asymmetric import ec

from ble import record
from ble.bridge import BLEBridge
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


class Pilot:
    '''a real server with ap.enabled owned by a stand-in autopilot, and the BLE bridge on a memory link'''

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
        self.autopilot.register(BooleanProperty('ap.enabled', False))
        self.bridge = BLEBridge(real_server.pipe_client(), clock=self.clock, link=self.link)
        asyncio.run(self.bridge.setup())
        real_server.start()
        self.pump(lambda: self.link.is_open)  # the stored ble.enabled has settled
        self.clock.step = 0

    def poll(self):
        self.autopilot.poll()
        asyncio.run(self.bridge.poll(0))

    def pump(self, until, *pollers):
        self.real_server.pump(until, self.poll, *pollers)

    def client(self, key, pilot_identity=None, mtu=23, **kwargs):
        connection = self.link.connect(mtu=mtu, **kwargs)
        return BLEClient(connection, key, pilot_identity or self.identity)


def new_key():
    return ec.generate_private_key(ec.SECP256R1())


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


KEY = new_key()


@pytest.fixture
def pilot(real_server):
    return Pilot(real_server, trusted=[KEY])


def connected(pilot, **kwargs):
    client = pilot.client(KEY, **kwargs)
    pilot.pump(lambda: client.established, client.poll)
    return client


def test_trusted_client_watches_and_sets_ap_enabled(pilot, real_server):
    client = pilot.client(KEY)
    pilot.pump(lambda: client.established, client.poll)

    lines = Lines(client)
    client.write('watch={"ap.enabled": true}\n')
    client.flush()
    pilot.pump(lambda: 'ap.enabled=false\n' in lines.lines, lines)

    tcp = real_server.raw_client()
    tcp.watch('ap.enabled')
    pilot.pump(lambda: 'ap.enabled' in tcp.values, tcp.receive)

    client.write('ap.enabled=true\n')
    client.flush()
    pilot.pump(lambda: tcp.values['ap.enabled'] is True and 'ap.enabled=true\n' in lines.lines,
               tcp.receive, lines)
