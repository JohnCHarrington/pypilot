"""
Latest value wins: a BLE client watching more than the link can carry.

The reference client on a 5 KB/s in-memory link, through the real bridge
code, to a real in-process pypilot server. Time is simulated: every pump
round advances the injected clock (which drives the link's throughput limit
and the scheduler) by TICK, and a stand-in IMU sets its values on that clock.
"""
import asyncio
import json

import pytest

pytest.importorskip('cryptography')

from cryptography.hazmat.primitives.asymmetric import ec

from ble.bridge import BLEBridge, JSONProperty
from ble.link import MemoryLink
from ble.reference_client import BLEClient
from ble.trust_store import TrustStore

TICK = .02
LINK_RATE = 5000  # bytes per second: the spec's design target

# a calibration-plot-like watch: three heavy values at 4 Hz (spec: 6-8 KB/s
# in all), a small fast one and a few small slow ones
HEAVY = {'imu.compass': 600, 'imu.compass.calibration.points': 700,
         'imu.compass.calibration.sigmapoints': 500}
HEAVY_PERIOD = .25
SMALL = {'imu.heading': .1, 'imu.error': 1, 'imu.warning': 1, 'imu.compass.calibration.age': 1}


class Clock:
    '''the injected clock: advances by step every time it is read, or only when told (step 0)'''

    def __init__(self):
        self.t = 1000.0
        self.step = .05

    def __call__(self):
        self.t += self.step
        return self.t


class Recording(JSONProperty):
    '''a writable value that remembers every value a client set'''

    def __init__(self, name):
        self.received = []
        super().__init__(name, 0)
        self.received = []

    def set(self, value):
        self.received.append(value)
        super().set(value)


class Pilot:
    '''a real server with a stand-in IMU producing calibration values, and the bridge on a memory link'''

    def __init__(self, real_server):
        self.real_server = real_server
        self.clock = Clock()
        self.link = MemoryLink(clock=self.clock)
        store = TrustStore.load_or_create(real_server.config_dir + 'ble_trust.json')
        self.identity = store.identity.public_key()
        self.key = ec.generate_private_key(ec.SECP256R1())
        store.add_client(self.key.public_key(), name='phone', address='AA:BB:CC:DD:EE:FF', now=1.0)
        real_server.write_config({'ble.enabled': True})
        self.imu = real_server.pipe_client()
        self.values = {name: self.imu.register(JSONProperty(name, ''))
                       for name in list(HEAVY) + list(SMALL)}
        self.command = self.imu.register(Recording('test.command'))
        self.bridge = BLEBridge(real_server.pipe_client(), clock=self.clock, link=self.link)
        asyncio.run(self.bridge.setup())
        real_server.start()
        self.pump(lambda: self.link.is_open)  # the stored ble.enabled has settled
        self.clock.step = 0
        self.next_set = {}

    def poll(self):
        self.imu.poll()
        asyncio.run(self.bridge.poll(0))

    def pump(self, until, *pollers, timeout=5):
        self.real_server.pump(until, self.poll, *pollers, timeout=timeout)

    def connect(self):
        connection = self.link.connect(mtu=185, bytes_per_second=LINK_RATE)
        client = BLEClient(connection, self.key, self.identity)
        self.pump(lambda: client.established, self.advance, client.poll)
        return client

    def advance(self):
        self.clock.t += TICK

    def produce(self):
        '''set every value that is due; each carries the time it was produced'''
        now = self.clock.t
        periods = dict.fromkeys(HEAVY, HEAVY_PERIOD) | SMALL
        for name, period in periods.items():
            if now >= self.next_set.get(name, 0):
                self.next_set[name] = now + period
                stamp = f'{now:.3f}:'
                self.values[name].set(stamp.ljust(HEAVY.get(name, 0), 'x'))


class Received:
    '''what a BLE client receives: every value line, and how old each was on arrival'''

    def __init__(self, pilot, client):
        self.pilot = pilot
        self.client = client
        self.lines = []
        self.updates = {}  # name -> [age on arrival, ...]

    def __call__(self):
        self.client.poll()
        while True:
            line = self.client.readline()
            if not line:
                return
            self.lines.append(line)
            name, data = line.rstrip('\n').split('=', 1)
            if name in self.pilot.values:
                produced = float(json.loads(data).split(':')[0])
                self.updates.setdefault(name, []).append(self.pilot.clock.t - produced)


def run_for(pilot, seconds, *pollers, until=lambda: False):
    '''pump, advancing simulated time by TICK a round, for seconds or until until()'''
    end = pilot.clock.t + seconds

    def tick():
        pilot.advance()
        pilot.produce()

    pilot.pump(lambda: until() or pilot.clock.t >= end, tick, *pollers, timeout=30)


@pytest.fixture
def pilot(real_server):
    return Pilot(real_server)


def watch_calibration(pilot, client):
    received = Received(pilot, client)
    client.write('watch=' + json.dumps(dict.fromkeys(pilot.values, True)) + '\n')
    client.flush()
    return received


def test_every_watched_value_keeps_updating_with_bounded_age_at_5kbs(pilot):
    client = pilot.connect()
    received = watch_calibration(pilot, client)
    run_for(pilot, 1, received)  # settle: the watch reaches the server, the first values arrive
    received.updates.clear()

    seconds = 4
    run_for(pilot, seconds, received)

    offered = sum(size / HEAVY_PERIOD for size in HEAVY.values())
    assert offered > 1.4 * LINK_RATE  # the watch really is more than the link carries
    for name in pilot.values:
        ages = received.updates.get(name, [])
        assert ages, f'{name} never updated'
        assert max(ages) < .8, f'{name} fell behind: {max(ages):.2f} s old'
    for name in HEAVY:
        rate = len(received.updates[name]) / seconds
        assert 1.5 < rate < 1 / HEAVY_PERIOD, f'{name} at {rate:.1f} Hz'


def test_a_small_value_is_not_starved_by_large_ones(pilot):
    client = pilot.connect()
    received = watch_calibration(pilot, client)
    run_for(pilot, 1, received)
    received.updates.clear()

    run_for(pilot, 4, received)

    small = len(received.updates['imu.heading'])
    heaviest = max(len(received.updates[name]) for name in HEAVY)
    # produced at 10 Hz, it goes once a round, as often as any heavy value (one either way at the window edges)
    assert small >= heaviest - 1
    assert max(received.updates['imu.heading']) < .8


def test_every_client_command_reaches_the_server_during_the_overload(pilot):
    client = pilot.connect()
    received = watch_calibration(pilot, client)
    run_for(pilot, 1, received)

    commands = iter(range(1, 301))

    def send_commands():
        for _ in range(2):  # 100 commands a second
            command = next(commands, None)
            if command is not None:
                client.write(f'test.command={command}\n')
        client.flush()

    run_for(pilot, 3, send_commands, received)  # 2 a tick for 3 s
    run_for(pilot, 2, received, until=lambda: pilot.command.received[-1:] == [300])
    assert pilot.command.received == list(range(1, 301))


def test_too_many_ordered_lines_is_an_overload(pilot):
    client = pilot.connect()
    received = Received(pilot, client)

    def flood():
        # each unknown name costs the client 6 bytes and the pilot a 34 byte error= line
        client.write('nope=1\n' * 40)
        client.flush()

    run_for(pilot, 10, flood, received, until=lambda: client.closed)
    assert client.closed
    assert client.alert.name == 'overload'
    assert received.lines and all(line.startswith('error=') for line in received.lines)
    pilot.pump(lambda: not pilot.link.connections)  # the pilot closed its side too
