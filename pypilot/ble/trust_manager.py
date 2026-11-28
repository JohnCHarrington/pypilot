"""The trust manager: pending trust requests and the ble.trust.* values.

Runs in the BLE bridge. A new client's TRUST_HELLO (trust.PilotTrust,
installed on each connection's PilotHandshake by attach()) starts a trust
request here. The manager picks a uniformly random 6-digit trust code and
publishes the request and the code as values, which any pypilot client can
watch (web UI, LCD, LAN TCP clients, trusted BLE clients):

  ble.trust.request  {"name", "address", "expires" (unix time)} or ""
  ble.trust.code     "123456" or ""
  ble.trust.deny     (writable) deny & ignore: true denies the pending
                     request; an address string ignores that address and
                     denies the pending request only if it is from there.
                     The address is ignored for 1 hour, the denied
                     connection gets the ignored alert.

Both clear when the request ends: the client became trusted, the code check
failed (the code is used up; a new attempt needs a new request), it was not
finished 120 s after it started (the expired alert, sent by the session,
even if the client has started the rounds), it was denied, or the
connection closed for any other reason (hung up, protocol error).

A TRUST_HELLO is checked, in order, against the ignore list (ignored), the
rate limit (rate-limited: the same address waits 10 s after any request
that ended without it becoming trusted, except a deny, which ignores it; and at most 6 requests a minute start overall) and the
pending request (busy: one at a time). Timing uses the injected monotonic
clock; the wall clock is only for the published expiry and "trusted" time.

Both values are JSON values: the requester's name is untrusted text, and a
plain Value would send it unescaped into every watcher's protocol stream.
"""
import secrets
import time

from values import JSONValue

from .handshake import TRUST_HELLO
from .record import BUSY, EXPIRED, IGNORED, INTERNAL, RATE_LIMITED, Alert
from .trust import PilotTrust

EXPIRY = 120  # seconds a trust code is valid for
RETRY_WAIT = 10  # seconds an address waits after a failed or expired request
RATE_WINDOW, RATE_LIMIT = 60, 6  # at most 6 requests a minute overall
IGNORE_TIME = 3600  # seconds "deny & ignore" ignores an address for


def random_code():
    return f'{secrets.randbelow(10 ** 6):06d}'


class DenyProperty(JSONValue):
    '''ble.trust.deny: writable; every set (even a repeated value) denies'''

    def __init__(self, on_deny):
        self.on_deny = None  # Value.__init__ sets the initial value first
        super().__init__('ble.trust.deny', '')
        self.info['writable'] = True
        self.on_deny = on_deny

    def set(self, value):
        super().set(value)
        if self.on_deny and value:
            self.on_deny(value)


class TrustRequest:
    def __init__(self, manager, connection, name, code, expires, started):
        self.manager = manager
        self.connection = connection
        self.name = name
        self.address = connection.address
        self.code = code
        self.expiry = EXPIRY
        self.deadline = started + EXPIRY  # the manager's clock: the request must be done by then
        self.expires = expires  # wall clock, for watchers

    def code_entered(self):
        '''the client's first commitment arrived; raise expired if too late'''
        if self.manager.expired(self):
            self.manager.end(self, failed=True)
            raise Alert(EXPIRED, 'the trust code has expired')

    def failed(self):
        self.manager.end(self, failed=True)

    def trusted(self, public_key):
        return self.manager.trusted(self, public_key)


class TrustManager:
    def __init__(self, client, trust_store=None, clock=time.monotonic, wall_clock=time.time, abort=None):
        self.trust_store = trust_store
        self.abort = abort  # abort(connection, code, detail): alert the connection's session and close
        self.clock = clock
        self.wall_clock = wall_clock
        self.random_code = random_code
        self.pending = None
        self.retry_after = {}  # address -> clock time it may make a request again
        self.recent = []  # clock times of the requests started in the last RATE_WINDOW
        self.ignored = {}  # address -> clock time "deny & ignore" ends
        self.request = client.register(JSONValue('ble.trust.request', ''))
        self.code = client.register(JSONValue('ble.trust.code', ''))
        self.deny_value = client.register(DenyProperty(self.deny))

    def attach(self, handshake, connection):
        '''let this connection's handshake take a trust request'''
        trust = PilotTrust(handshake, lambda name: self.begin(name, connection))
        handshake.hello_handlers[TRUST_HELLO] = trust.hello

    def begin(self, name, connection):
        now = self.clock()
        self.forget(now)
        if connection.address in self.ignored:
            raise Alert(IGNORED, 'trust requests from this address are ignored')
        if connection.address in self.retry_after:
            raise Alert(RATE_LIMITED, 'wait before making another trust request')
        if len(self.recent) >= RATE_LIMIT:
            raise Alert(RATE_LIMITED, 'too many trust requests, try again in a minute')
        if self.pending:
            raise Alert(BUSY, 'a trust request is already pending')
        if not self.trust_store:
            raise Alert(INTERNAL, 'no trust store')
        request = TrustRequest(self, connection, name, self.random_code(),
                               self.wall_clock() + EXPIRY, now)
        self.pending = request
        self.recent.append(now)
        self.request.set({'name': request.name, 'address': request.address, 'expires': request.expires})
        self.code.set(request.code)
        return request

    def forget(self, now):
        '''drop waits and requests that are over'''
        self.retry_after = {a: t for a, t in self.retry_after.items() if t > now}
        self.recent = [t for t in self.recent if t > now - RATE_WINDOW]
        self.ignored = {a: t for a, t in self.ignored.items() if t > now}

    def expired(self, request):
        return self.clock() >= request.deadline

    def end(self, request, failed=False):
        if failed:
            self.retry_after[request.address] = self.clock() + RETRY_WAIT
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

    def deny(self, value):
        '''deny & ignore: value is the address to ignore, or true for the pending request's'''
        request = self.pending
        if isinstance(value, str):
            address = value
        elif request:
            address = request.address
        else:
            return
        self.ignored[address] = self.clock() + IGNORE_TIME
        print('BLE: ignoring trust requests from ' + address + ' for 1 hour')
        if request and request.address == address:
            self.end(request)
            if self.abort:
                self.abort(request.connection, IGNORED, 'trust request denied')

    def poll(self):
        '''end a request whose connection has gone without it becoming trusted

        The session enforces the expiry: it sends the expired alert and
        closes the connection once the request's deadline has passed.
        '''
        request = self.pending
        if request and request.connection.closed:  # hung up, expired, timed out or broke the protocol
            self.end(request, failed=True)
