"""A BLE session: one per BLE connection, on the pilot.

The session runs the pilot's handshake over a RecordChannel. Once it is
established it opens its own localhost TCP connection to the pypilot server
(so watches stay per client, as for TCP clients) and forwards:

  client -> server  decrypted DATA is split into lines and each line is sent
                    as soon as it is complete, unchanged, except `udp_port=`
                    lines, which are dropped
  server -> client  every line read from the server goes into the outgoing
                    queue; lines are taken from it as the link has room

Before the session is established only handshake records are accepted. A
handshake that takes longer than HANDSHAKE_TIMEOUT gets the timeout alert,
unless the handshake sets a deadline (on the session's clock): a trust
request waits for the user to type the trust code, and one not finished by
its deadline, when the code expires, gets the expired alert.

The outgoing queue is replaceable (Session(queue=...)): any object with
push(line), pop() -> line or None and len(). push may raise record.Alert
(say, overload) to end the session. The default is the scheduler's
LatestValueQueue (latest value wins, see scheduler.py); FifoQueue is the
simple one.
"""
import collections
import socket

from . import handshake as hs
from .record import DATA, EXPIRED, INTERNAL, PROTOCOL, TIMEOUT, Alert, RecordChannel
from .scheduler import LatestValueQueue

HANDSHAKE_TIMEOUT = 10.0
DROPPED_PREFIXES = (b'udp_port=',)


class FifoQueue:
    '''server lines to the client, first in first out'''

    def __init__(self):
        self.lines = collections.deque()

    def push(self, line):
        self.lines.append(line)

    def pop(self):
        return self.lines.popleft() if self.lines else None

    def __len__(self):
        return len(self.lines)


def connect_server():
    '''a localhost TCP connection to the pypilot server'''
    import server  # its DEFAULT_PORT honours PYPILOT_PORT
    return socket.create_connection(('127.0.0.1', server.DEFAULT_PORT))


class Session:
    def __init__(self, connection, handshake, clock, connect_server=connect_server, queue=None):
        self.handshake = handshake
        self.clock = clock
        self.connect_server = connect_server
        self.queue = queue if queue is not None else LatestValueQueue()
        self.started = clock()
        self.established = False
        self.client_id = None
        self.server = None
        self.from_client = bytearray()  # partial line from the client
        self.to_server = bytearray()
        self.from_server = bytearray()  # partial line from the server
        self.channel = RecordChannel(connection, self._record, self._closed)

    @property
    def address(self):
        return self.channel.connection.address

    @property
    def closed(self):
        return self.channel.closed

    @property
    def alert(self):
        return self.channel.alert

    def owns(self, connection):
        '''whether this session runs over that BLE connection'''
        return self.channel.connection is connection

    def abort(self, code, detail=''):
        '''send an alert and close, e.g. revoked'''
        self.channel.abort(Alert(code, detail))

    def close(self):
        self.channel.close()

    def fileno(self):
        '''the server connection's fd, to wake the event loop on, or None'''
        return self.server.fileno() if self.server else None

    # -- records from the client ----------------------------------------

    def _record(self, record_type, body):
        if record_type == DATA:
            if not self.established:
                raise Alert(PROTOCOL, 'data before the session is established')
            self._client_data(body)
        elif self.established:
            raise Alert(PROTOCOL, f'unexpected record type {record_type}')
        else:
            self._check_deadline()  # a handshake message after the deadline is too late
            self._apply(self.handshake.receive(record_type, body))

    def _check_deadline(self):
        deadline = getattr(self.handshake, 'deadline', None)  # a trust request's expiry
        if deadline is not None:
            if self.clock() >= deadline:
                raise Alert(EXPIRED, 'the trust code has expired')
        elif self.clock() - self.started > HANDSHAKE_TIMEOUT:
            raise Alert(TIMEOUT, 'handshake not finished in time')

    def _apply(self, events):
        for event in events:
            if isinstance(event, hs.Send):
                self.channel.write(event.record_type, event.body)
            elif isinstance(event, hs.Keys):
                self.channel.set_keys(event.send, event.receive)
            elif isinstance(event, hs.Established):
                self._establish(event.peer)

    def _establish(self, client_id):
        try:
            self.server = self.connect_server()
        except OSError as e:
            raise Alert(INTERNAL, f'cannot reach the pypilot server: {e}') from e
        self.server.setblocking(False)
        self.client_id = client_id
        self.established = True
        self.channel.write_data(b'')  # confirms the keys

    def _client_data(self, data):
        self.from_client += data
        *lines, rest = bytes(self.from_client).split(b'\n')
        self.from_client = bytearray(rest)
        for line in lines:
            if not line.startswith(DROPPED_PREFIXES):
                self.to_server += line + b'\n'
        self._flush_server()

    # -- the server connection ------------------------------------------

    def _flush_server(self):
        while self.to_server and self.server:
            try:
                count = self.server.send(self.to_server)
            except BlockingIOError:
                return
            except OSError as e:
                raise Alert(INTERNAL, f'pypilot server connection failed: {e}') from e
            del self.to_server[:count]

    def _read_server(self):
        while True:
            try:
                data = self.server.recv(65536)
            except BlockingIOError:
                return
            except OSError as e:
                raise Alert(INTERNAL, f'pypilot server connection failed: {e}') from e
            if not data:
                raise Alert(INTERNAL, 'pypilot server closed the connection')
            self.from_server += data
            *lines, rest = bytes(self.from_server).split(b'\n')
            self.from_server = bytearray(rest)
            for line in lines:
                self.queue.push(line + b'\n')

    def _send_queued(self):
        '''move lines from the queue into records while the link keeps up'''
        connection = self.channel.connection
        while len(self.queue) and self.channel.pending < connection.mtu:
            self.channel.write_data(self.queue.pop())
            self.channel.flush()

    def poll(self):
        if self.closed:
            return
        try:
            self.channel.poll()
            if self.channel.closing:
                return
            if not self.established:
                self._check_deadline()
            else:
                self._flush_server()
                self._read_server()
                self._send_queued()
            self.channel.flush()
        except Alert as alert:
            self.channel.abort(alert)

    def _closed(self):
        if self.server:
            self.server.close()
            self.server = None
