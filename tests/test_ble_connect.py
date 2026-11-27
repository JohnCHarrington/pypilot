"""
A trusted client connecting over the BLE transport: the reference client on
the in-memory link, through the real bridge code, to a real in-process
pypilot server.
"""
import asyncio

import pytest

pytest.importorskip('cryptography')

from cryptography.hazmat.primitives.asymmetric import ec

from ble import handshake, record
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
        self.autopilot.register(JSONProperty('test.text', ''))  # any string, set over TCP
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

    def client(self, key, pilot_identity=None, mtu=23, wire=None, **kwargs):
        '''a reference client on a new in-memory connection; wire sees the packets it sends'''
        connection = self.link.connect(mtu=mtu, **kwargs)
        connection.wire = wire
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


def refused(pilot, client):
    pilot.pump(lambda: client.closed, client.poll)
    pilot.pump(lambda: not pilot.link.connections)  # the pilot closed its side too
    return client.alert


def test_client_not_in_trust_store_is_not_trusted(pilot):
    client = pilot.client(new_key())
    alert = refused(pilot, client)
    assert alert.name == 'not-trusted'
    assert not client.established


def test_client_whose_signature_fails_is_not_trusted(pilot):
    corrupted = []

    def corrupt_signature(packet):
        if packet[2] == record.HANDSHAKE and packet[4] == handshake.CONNECT_CLIENT:
            packet = packet[:-1] + bytes([packet[-1] ^ 1])
            corrupted.append(packet)
        return [packet]

    client = pilot.client(KEY, mtu=185, wire=corrupt_signature)
    assert refused(pilot, client).name == 'not-trusted'
    assert corrupted


def test_changed_pilot_identity_is_refused_by_the_client(pilot):
    client = pilot.client(KEY, pilot_identity=new_key().public_key())
    alert = refused(pilot, client)
    assert alert.name == 'identity'
    assert 'pilot identity changed' in str(alert)
    assert not client.established


class RawConnection:
    '''a client end of the in-memory link that sends hand-made records'''

    def __init__(self, pilot):
        self.connection = pilot.link.connect(mtu=185)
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


@pytest.mark.parametrize('record_type', [record.DATA, record.SECURE_HANDSHAKE])
def test_only_handshake_records_before_the_session_is_established(pilot, record_type):
    raw = RawConnection(pilot)
    raw.send(record.encode(record_type, bytes(40)))
    pilot.pump(lambda: raw.connection.closed, raw.connection.poll)
    [(kind, body)] = raw.records()
    assert kind == record.ALERT and record.Alert.from_body(body).name == 'protocol'


def test_data_after_hello_is_refused_before_the_session_is_established(pilot):
    raw = RawConnection(pilot)
    hello = handshake.ClientHandshake(KEY, pilot.identity).start()[0]
    raw.send(record.encode(hello.record_type, hello.body))
    pilot.pump(lambda: raw.records(), raw.connection.poll)
    assert raw.records()[0][0] == record.HANDSHAKE  # CONNECT_PILOT
    raw.send(record.encode(record.DATA, bytes(40)))
    pilot.pump(lambda: raw.connection.closed, raw.connection.poll)
    kind, body = raw.records()[-1]
    assert kind == record.ALERT and record.Alert.from_body(body).name == 'protocol'


def data_records(packets):
    '''the DATA records in a direction's packets, from the record headers'''
    decoder = record.Decoder()
    decoder.feed(b''.join(packets))
    return [body for _head, t, _flags, body in decoder.records() if t == record.DATA]


def test_lines_spanning_several_records_are_reassembled(pilot, real_server):
    to_pilot, to_client = [], []
    client = connected(pilot, mtu=23, wire=lambda p: to_pilot.append(p) or [p])
    pilot.link.connections[-1].wire = lambda p: to_client.append(p) or [p]
    lines = Lines(client)
    tcp = real_server.raw_client()
    tcp.watch('ap.enabled')

    client.write('watch={"test.text": true}\n')
    client.write('ap.enabled=' + ' ' * 2500 + 'true\n')  # a 2.5 KB line from the client
    client.flush()
    pilot.pump(lambda: tcp.values.get('ap.enabled') is True, tcp.receive)

    text = ''.join(chr(ord('a') + i % 26) for i in range(3000))
    tcp.set('test.text', text)  # a 3 KB line to the client
    pilot.pump(lambda: f'test.text="{text}"\n' in lines.lines, lines)

    for direction in (to_pilot, to_client):
        sizes = [len(body) - record.TAG_SIZE for body in data_records(direction)]
        assert max(sizes) == record.MAX_DATA  # long lines span several records of at most 1024 bytes


def test_udp_port_lines_never_reach_the_server(pilot, real_server):
    # over TCP the server answers this out-of-range udp_port with an error
    tcp = real_server.raw_client()
    tcp.send('udp_port=1', 'watch={"ap.enabled": true}')
    pilot.pump(lambda: tcp.errors and 'ap.enabled' in tcp.values, tcp.receive)

    client = connected(pilot)
    lines = Lines(client)
    client.write('udp_port=1\nwatch={"ap.enabled": true}\n')
    client.flush()
    pilot.pump(lambda: 'ap.enabled=false\n' in lines.lines, lines)
    client.write('udp_port=1\n')
    client.write('ap.enabled=true\n')
    client.flush()
    pilot.pump(lambda: 'ap.enabled=true\n' in lines.lines, lines)
    assert not [line for line in lines.lines if line.startswith('error=')]


def test_works_over_a_slow_link_with_small_packets(pilot, real_server):
    pilot.clock.step = .002  # time passes, so the link's throughput budget refills
    client = connected(pilot, mtu=23, bytes_per_second=2000)
    lines = Lines(client)
    client.write('watch={"test.text": true}\n')
    client.flush()
    text = 'y' * 1500
    tcp = real_server.raw_client()
    tcp.set('test.text', text)
    pilot.pump(lambda: f'test.text="{text}"\n' in lines.lines, lines)
