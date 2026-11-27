"""The Python reference client for the BLE transport (library part).

BLEClient runs the client side of the connect handshake over any link
Connection (the in-memory pair in tests, bleak on a laptop) and then offers
the same line interface as a pypilot connection (LineBufferedNonBlockingSocket):

  write(line)   queue pypilot protocol text ('name=value\\n', 'watch={...}\\n')
  flush()       send what was written (held back until the session is established)
  recvdata()    poll the link; True if lines are ready
  readline()    the next received line including '\\n', or '' if none
  close(), fileno()

Call poll() regularly (recvdata does). `established`, `closed`, and `alert`
(the record.Alert that ended the connection, from either side) report state.
A pilot that cannot prove the stored pilot identity is refused with the
identity alert ("pilot identity changed"); the client never offers to
accept the new identity.

BLEClient.request_trust(connection, identity, name) makes a trust request
instead: once `trust_pending` (seconds until the code expires) is set, ask
the user for the trust code and call enter_code(code). When the client is
established, `pilot_identity` is the pilot identity public key to store.
"""
from . import handshake as hs
from . import trust
from .record import DATA, PROTOCOL, Alert, RecordChannel


class BLEClient:
    def __init__(self, connection, identity, pilot_identity, handshake=None):
        '''identity: this client's private key; pilot_identity: the trusted pilot's public key'''
        self.handshake = handshake or hs.ClientHandshake(identity, pilot_identity)
        self.established = False
        self.out_buffer = bytearray()
        self.in_buffer = bytearray()
        self.channel = RecordChannel(connection, self._record)
        self._apply(self.handshake.start())
        self.channel.flush()

    @classmethod
    def request_trust(cls, connection, identity, name):
        '''a new client asking the pilot to trust it'''
        return cls(connection, identity, None, handshake=trust.ClientTrust(identity, name))

    @property
    def trust_pending(self):
        '''seconds until the trust code expires, once the pilot is waiting for it'''
        return getattr(self.handshake, 'pending', None)

    def enter_code(self, code):
        self._apply(self.handshake.enter_code(code))
        self.channel.flush()

    @property
    def pilot_identity(self):
        return self.handshake.pilot_identity

    @property
    def closed(self):
        return self.channel.closed

    @property
    def alert(self):
        return self.channel.alert

    def _apply(self, events):
        for event in events:
            if isinstance(event, hs.Send):
                self.channel.write(event.record_type, event.body)
            elif isinstance(event, hs.Keys):
                self.channel.set_keys(event.send, event.receive)
            elif isinstance(event, hs.Established):
                self.established = True

    def _record(self, record_type, body):
        if record_type == DATA:
            if not self.established:
                if not self.handshake.awaiting_confirm:
                    raise Alert(PROTOCOL, 'data before the handshake')
                self._apply(self.handshake.confirmed())
            self.in_buffer += body
        elif self.established:
            raise Alert(PROTOCOL, f'unexpected record type {record_type}')
        else:
            self._apply(self.handshake.receive(record_type, body))

    def poll(self):
        self.channel.poll()
        self.flush()

    # -- the pypilot connection interface ---------------------------------

    def write(self, data):
        self.out_buffer += data.encode() if isinstance(data, str) else data

    def flush(self):
        if self.established and self.out_buffer and not self.channel.closing:
            self.channel.write_data(self.out_buffer)
            self.out_buffer = bytearray()
        self.channel.flush()

    def recvdata(self):
        self.poll()
        return b'\n' in self.in_buffer

    def readline(self):
        i = self.in_buffer.find(b'\n')
        if i < 0:
            return ''
        line = bytes(self.in_buffer[:i + 1])
        del self.in_buffer[:i + 1]
        return line.decode()

    def fileno(self):
        return 0  # nothing to poll: call poll()

    def close(self):
        self.channel.close()
