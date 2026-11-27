"""The trust manager: pending trust requests and the ble.trust.* values.

Runs in the BLE bridge. A new client's TRUST_HELLO (trust.PilotTrust,
installed on each connection's PilotHandshake by attach()) starts a trust
request here. The manager picks a uniformly random 6-digit trust code and
publishes the request and the code as values, which any pypilot client can
watch (web UI, LCD, LAN TCP clients, trusted BLE clients):

  ble.trust.request  {"name", "address", "expires" (unix time)} or ""
  ble.trust.code     "123456" or ""

Both clear when the request ends: the client became trusted, the code check
failed (the code is used up; a new attempt needs a new request) or the
connection closed. Only one request is pending at a time.

Both values are JSON values: the requester's name is untrusted text, and a
plain Value would send it unescaped into every watcher's protocol stream.
"""
import secrets
import time

from values import JSONValue

from .handshake import TRUST_HELLO
from .record import BUSY, INTERNAL, Alert
from .trust import PilotTrust

EXPIRY = 120  # seconds a trust code is valid for


def random_code():
    return f'{secrets.randbelow(10 ** 6):06d}'


class TrustRequest:
    def __init__(self, manager, connection, name, code, expires):
        self.manager = manager
        self.connection = connection
        self.name = name
        self.address = connection.address
        self.code = code
        self.expiry = EXPIRY
        self.expires = expires  # wall clock

    def failed(self):
        self.manager.end(self)

    def trusted(self, public_key):
        return self.manager.trusted(self, public_key)


class TrustManager:
    def __init__(self, client, trust_store=None, clock=time.monotonic, wall_clock=time.time):
        self.trust_store = trust_store
        self.clock = clock
        self.wall_clock = wall_clock
        self.random_code = random_code
        self.pending = None
        self.request = client.register(JSONValue('ble.trust.request', ''))
        self.code = client.register(JSONValue('ble.trust.code', ''))

    def attach(self, handshake, connection):
        '''let this connection's handshake take a trust request'''
        trust = PilotTrust(handshake, lambda name: self.begin(name, connection))
        handshake.hello_handlers[TRUST_HELLO] = trust.hello

    def begin(self, name, connection):
        if self.pending:
            raise Alert(BUSY, 'a trust request is already pending')
        if not self.trust_store:
            raise Alert(INTERNAL, 'no trust store')
        request = TrustRequest(self, connection, name, self.random_code(), self.wall_clock() + EXPIRY)
        self.pending = request
        self.request.set({'name': request.name, 'address': request.address, 'expires': request.expires})
        self.code.set(request.code)
        return request

    def end(self, request):
        if self.pending is request:
            self.pending = None
            self.request.set('')
            self.code.set('')

    def trusted(self, request, public_key):
        '''store the client as trusted; returns its client id'''
        self.end(request)
        client_id = self.trust_store.add_client(public_key, name=request.name, address=request.address,
                                                now=self.wall_clock())
        return bytes.fromhex(client_id)

    def poll(self):
        '''end a request whose connection has gone'''
        if self.pending and self.pending.connection.closed:
            self.end(self.pending)
