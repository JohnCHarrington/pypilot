"""The BLE bridge: a child process that owns the ble.* values.

Started from the sensors setup like the N2K bridge. BLE() decides at startup
whether the bridge can run at all (dependencies, server multiprocessing);
BLEBridge is the bridge itself, which runs in its own process so a BlueZ or
D-Bus failure can never take down the autopilot. ble.enabled is a runtime
switch: with it off the bridge keeps running (so clients can switch it on)
but does not start the BLE link.

Trust requests and the ble.trust.* values are the trust manager's
(trust_manager.py); the bridge attaches it to every connection's handshake.

The bridge takes the BLE link (link.py) and a clock as arguments, so tests
run it on the in-memory link with an injected clock. It gives the link
ble.name and the pilot identity to advertise and serve (gatt.py), again
whenever ble.name changes, and opens the link while enabled and runs one Session (session.py) per connection, up to
ble.max_clients: below the cap it advertises, at the cap it stops and a
further connection gets the busy alert. ble.status says which, with the
number of connected clients.
"""
import asyncio
import importlib
import logging
import multiprocessing
import socket
import time

from client import pypilotClient
from values import BooleanProperty, JSONValue, RangeProperty

DEPENDENCIES = ('cryptography', 'dbus_next')

log = logging.getLogger('ble')


def missing_dependency():
    '''why the BLE transport cannot run here, or None'''
    for name in DEPENDENCIES:
        try:
            importlib.import_module(name)
        except Exception as e:
            return f'{name} failed to import: {e}'
    return None


class JSONProperty(JSONValue):
    '''a writable value sent as JSON, so any string (quotes, newlines) is safe'''

    def __init__(self, name, initial, **kwargs):
        super().__init__(name, initial, **kwargs)
        self.info['writable'] = True


class BLEBridge:
    # The persistent ble.* settings arrive from the server some time after
    # they are registered.  Wait until data is arriving and they have stopped
    # changing, so a pilot with BLE enabled doesn't first report disabled.
    SETTINGS_SETTLE_TIME = 1.0
    SETTINGS_MAX_WAIT = 10.0

    def __init__(self, client, trust_store_path=None, clock=time.monotonic, link=None,
                 wall_clock=time.time):
        self.client = client  # a pipe client: the bridge owns the ble.* values
        self.link = link  # the BLE link; None until the BlueZ link exists
        self.sessions = []
        self.refused = []  # RecordChannels sending the busy alert
        self.loop = None
        self.watched_fds = set()
        self.trust_store_path = trust_store_path
        self.clock = clock
        self.wall_clock = wall_clock  # when trusted / last connected
        self.access = None
        self.trust_store = None
        self.trust_store_error = None
        self.applied = None  # the settings the current status reflects
        self.link_name = None  # the ble.name the link was last given
        self.wake_event = None

    async def setup(self):
        register = self.client.register
        self.enabled = register(BooleanProperty('ble.enabled', False, persistent=True))
        self.name = register(JSONProperty('ble.name', socket.gethostname(), persistent=True))
        self.max_clients = register(RangeProperty('ble.max_clients', 3, 1, 5, step=1, persistent=True))
        self.status = register(JSONValue('ble.status', 'starting'))
        self.identity = register(JSONValue('ble.identity', ''))

        from .trust_store import TrustStore
        try:
            self.trust_store = TrustStore.load_or_create(self.trust_store_path)
            self.identity.set(self.trust_store.fingerprint())
        except Exception as e:
            self.trust_store_error = f'trust store: {e}'
        from .trust_manager import TrustManager
        self.trust = TrustManager(self.client, self.trust_store, clock=self.clock, wall_clock=self.wall_clock,
                                  abort=self.abort_connection)

        from .access import Access
        self.access = Access(register, self.trust_store, self.wall_clock)

        self.settings_start_time = self.pending_time = self.clock()
        self.pending_settings = None

    def settings(self):
        return (self.enabled.value, self.name.value, self.max_clients.value)

    def settings_settled(self):
        t = self.clock()
        current = self.settings()
        if current != self.pending_settings or not self.client.received_data:
            self.pending_settings = current
            self.pending_time = t
        if t - self.settings_start_time >= self.SETTINGS_MAX_WAIT:
            return True
        return t - self.pending_time >= self.SETTINGS_SETTLE_TIME

    def set_status(self, status, reason=''):
        report = log.warning if status.startswith('error') else log.info
        report('BLE: %s', status + (', ' + reason if reason else ''))
        self.status.set(status)

    def apply_settings(self):
        if self.applied is None and not self.settings_settled():
            return
        self.apply_pilot_info()
        enabled = self.enabled.value
        if enabled == self.applied:
            return
        self.applied = enabled
        if not enabled:
            self.close_link()
            self.set_status('disabled', 'ble.enabled is off')
        elif self.trust_store_error:
            self.set_status('error: ' + self.trust_store_error)
        elif self.link:
            self.link.open(self.connection_opened)
            self.update_advertising()
        else:
            self.set_status('enabled')

    def apply_pilot_info(self):
        '''tell the link what to advertise and serve in INFO: ble.name and the pilot identity'''
        name = self.name.value if isinstance(self.name.value, str) else str(self.name.value)
        if not (self.link and self.trust_store) or name == self.link_name:
            return
        from . import gatt, trust_store
        fingerprint = trust_store.fingerprint(self.trust_store.identity.public_key())
        self.link.set_pilot_info(name, fingerprint[:gatt.FINGERPRINT_PREFIX], gatt.info_value(fingerprint, name))
        self.link_name = name

    def update_advertising(self):
        '''advertise while below ble.max_clients; status shows it and the client count'''
        if not (self.link and self.link.is_open):
            return
        count, cap = len(self.sessions), self.max_clients.value
        advertise = count < cap
        if advertise != self.link.advertising:
            self.link.set_advertising(advertise)
        status = ('advertising' if advertise else 'not advertising') + \
            f', {count} of {cap} clients connected'
        if status != self.status.value:
            self.set_status(status)

    def close_link(self):
        if self.link and self.link.is_open:
            if self.link.advertising:
                self.link.set_advertising(False)
            self.link.close()
        for session in self.sessions:
            session.close()
        self.poll_sessions()

    # -- sessions ---------------------------------------------------------

    def lookup_client(self, client_id):
        return self.trust_store.client_public_key(client_id)

    def connection_opened(self, connection):
        from .handshake import PilotHandshake
        from .record import BUSY
        from .session import Session
        if len(self.sessions) >= self.max_clients.value:
            self.refuse(connection, BUSY, f'{len(self.sessions)} clients already connected')
            return
        handshake = PilotHandshake(self.trust_store.identity, self.lookup_client)
        self.trust.attach(handshake, connection)
        self.sessions.append(Session(connection, handshake, self.clock))
        self.update_advertising()

    def abort_connection(self, connection, code, detail):
        '''send the alert on this connection's session and close it'''
        for session in self.sessions:
            if session.channel.connection is connection:
                session.abort(code, detail)

    def refuse(self, connection, code, detail):
        '''send a new connection an alert and close it, without a session'''
        from .record import Alert, RecordChannel
        channel = RecordChannel(connection, lambda record_type, body: None)
        channel.abort(Alert(code, detail))
        self.refused.append(channel)

    def poll_sessions(self):
        if self.link:
            self.link.poll()
        for session in self.sessions:
            session.poll()
        for channel in self.refused:
            channel.poll()
        self.sessions = [s for s in self.sessions if not s.closed]
        self.refused = [c for c in self.refused if not c.closed]
        if self.access:
            self.access.update(self.sessions)
        self.update_advertising()
        self.trust.poll()
        self.watch_session_fds()

    def watch_session_fds(self):
        '''wake the event loop when a session's server connection has data'''
        if not self.loop:
            return
        fds = {s.fileno() for s in self.sessions} - {None}
        for fd in fds - self.watched_fds:
            self.loop.add_reader(fd, self.wake)
        for fd in self.watched_fds - fds:
            self.loop.remove_reader(fd)
        self.watched_fds = fds

    async def poll(self, timeout=.1):
        event = self.wake_event
        if event:
            event.clear()  # anything arriving from here on runs the next poll
        self.client.receive()  # applies sets to the values we own
        self.apply_settings()
        self.poll_sessions()
        if timeout:
            if event:
                try:
                    await asyncio.wait_for(event.wait(), timeout)
                except asyncio.TimeoutError:
                    pass
            else:
                await asyncio.sleep(timeout)

    def wake(self):
        if self.wake_event:
            self.wake_event.set()

    async def run(self):
        await self.setup()
        self.wake_event = asyncio.Event()
        self.loop = asyncio.get_running_loop()
        fd = self.client.connection.fileno()
        if fd:
            asyncio.get_running_loop().add_reader(fd, self.wake)
        while True:
            await self.poll()

    def process_main(self):
        asyncio.run(self.run())


def start_bridge_process(server):
    '''the bridge's pipe client must exist before the server runs, so build it here, then fork'''
    client = pypilotClient(server)
    client.connection.name += 'blebridge'
    bridge = BLEBridge(client)
    process = multiprocessing.get_context('fork').Process(target=bridge.process_main,
                                                          name='ble', daemon=True)
    process.start()
    return process


class BLE:
    '''in the autopilot process: start the bridge if BLE can run here'''

    def __init__(self, sensors):
        self.process = None
        reason = missing_dependency()
        if reason:
            log.warning('BLE: disabled, %s', reason)
            return
        server = sensors.client.server
        if not server.multiprocessing:
            log.warning('BLE: disabled, server multiprocessing is off')
            return
        self.process = start_bridge_process(server)

    def poll(self):
        pass  # the bridge sends nothing back to the autopilot
