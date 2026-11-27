"""The BLE transport's handshakes as pure state machines, one per role.

Nothing here does I/O. Each machine takes the records it receives
(receive(record_type, body)) and returns a list of events for its owner to
apply in order:

  Send(record_type, body)   write this record
  Keys(send, receive)       install these AES keys; later records are sealed
  Established(peer)         the handshake is done (pilot: the client id;
                            client: the pilot fingerprint)

A failure raises record.Alert with the alert to send.

Handshake messages are the body of a HANDSHAKE (or SECURE_HANDSHAKE) record:
one message-type byte, then fixed-size fields. Keys are 65-byte uncompressed
P-256 points, signatures raw 64-byte r || s (see crypto.py).

  CONNECT_HELLO  0x01  version (1) | eC (65)
  CONNECT_PILOT  0x02  eP (65) | sigP (64)
  CONNECT_CLIENT 0x03  client id (16) | sigC (64)
  TRUST_*        0x10-0x15, the trust request (spec #3), not handled here yet

Connect handshake (spec #3):
  sigP = sign(pilot identity, SHA-256("pypilot-ble connect pilot v1" | eC | eP))
  TH   = SHA-256("pypilot-ble connect client v1" | eC | eP | fpr(pilot) | fpr(client))
  sigC = sign(client key, TH)
  keys = HKDF-SHA-256(ECDH(eC, eP), salt TH, info "pypilot-ble c2p v1" / "pypilot-ble p2c v1")
Then the pilot sends an empty DATA record; the client is established when it
decrypts it (the owner of ClientHandshake calls confirmed()).

PilotHandshake dispatches on the first message through `hello_handlers`; the
trust request adds TRUST_HELLO there (a handler sets `state` and `accepts`
for the rest of its exchange).
"""
from dataclasses import dataclass

from . import crypto
from .record import HANDSHAKE, IDENTITY, NOT_TRUSTED, PROTOCOL, VERSION, Alert

PROTOCOL_VERSION = 1

CONNECT_HELLO = 0x01
CONNECT_PILOT = 0x02
CONNECT_CLIENT = 0x03
TRUST_HELLO = 0x10
TRUST_PENDING = 0x11
TRUST_COMMIT = 0x12
TRUST_REVEAL = 0x13
TRUST_PILOT = 0x14
TRUST_CLIENT = 0x15

CONNECT_PILOT_LABEL = b'pypilot-ble connect pilot v1'
CONNECT_CLIENT_LABEL = b'pypilot-ble connect client v1'
C2P_INFO = b'pypilot-ble c2p v1'
P2C_INFO = b'pypilot-ble p2c v1'

K, S, ID = crypto.PUBLIC_KEY_SIZE, crypto.SIGNATURE_SIZE, crypto.CLIENT_ID_SIZE


@dataclass
class Send:
    record_type: int
    body: bytes


@dataclass
class Keys:
    send: bytes
    receive: bytes


@dataclass
class Established:
    peer: bytes


def message(kind, *fields):
    return bytes([kind]) + b''.join(fields)


def fields(body, kind, *sizes):
    '''split a message of this kind into fields of these sizes, or raise a protocol alert'''
    if not body or body[0] != kind or len(body) != 1 + sum(sizes):
        raise Alert(PROTOCOL, f'malformed handshake message {body[:1].hex()}')
    out, i = [], 1
    for size in sizes:
        out.append(bytes(body[i:i + size]))
        i += size
    return out


def load_ephemeral(data):
    try:
        return crypto.load_public_key(data)
    except ValueError:
        raise Alert(PROTOCOL, 'invalid ephemeral key') from None


def pilot_signed(eC, eP):
    return crypto.sha256(CONNECT_PILOT_LABEL, eC, eP)


def connect_transcript(eC, eP, pilot_fpr, client_fpr):
    return crypto.sha256(CONNECT_CLIENT_LABEL, eC, eP, pilot_fpr, client_fpr)


def derive_keys(ephemeral, peer_ephemeral, salt, c2p_info=C2P_INFO, p2c_info=P2C_INFO):
    '''(c2p, p2c) keys'''
    shared = crypto.ecdh(ephemeral, peer_ephemeral)
    return crypto.hkdf(shared, salt, c2p_info), crypto.hkdf(shared, salt, p2c_info)


class PilotHandshake:
    '''the pilot's side

    identity: the pilot identity's private key
    lookup_client(client_id) -> the trusted client's public key, or None
    '''

    def __init__(self, identity, lookup_client):
        self.identity = identity
        self.lookup_client = lookup_client
        self.hello_handlers = {CONNECT_HELLO: self._connect_hello}
        self.state = self._hello
        self.accepts = (HANDSHAKE,)  # record types the current state takes
        self.client_id = None
        self.done = False

    def receive(self, record_type, body):
        if self.done or record_type not in self.accepts:
            raise Alert(PROTOCOL, f'unexpected record type {record_type} during handshake')
        return self.state(record_type, body)

    def _hello(self, record_type, body):
        handler = self.hello_handlers.get(body[0] if body else None)
        if not handler:
            raise Alert(PROTOCOL, 'expected a hello')
        return handler(body)

    def _connect_hello(self, body):
        if len(body) >= 2 and body[1] != PROTOCOL_VERSION:
            raise Alert(VERSION, f'protocol version {body[1]} not supported, need {PROTOCOL_VERSION}')
        _version, self.eC = fields(body, CONNECT_HELLO, 1, K)
        self.client_ephemeral = load_ephemeral(self.eC)
        self.ephemeral = crypto.generate_key()
        self.eP = crypto.public_key_bytes(self.ephemeral.public_key())
        sigP = crypto.sign(self.identity, pilot_signed(self.eC, self.eP))
        self.state = self._connect_client
        return [Send(HANDSHAKE, message(CONNECT_PILOT, self.eP, sigP))]

    def _connect_client(self, record_type, body):
        client_id, sigC = fields(body, CONNECT_CLIENT, ID, S)
        client_key = self.lookup_client(client_id)
        if client_key is None:
            raise Alert(NOT_TRUSTED, 'unknown client')
        th = connect_transcript(self.eC, self.eP, crypto.fingerprint(self.identity.public_key()),
                                crypto.fingerprint(client_key))
        if not crypto.verify(client_key, sigC, th):
            raise Alert(NOT_TRUSTED, 'client signature failed')
        c2p, p2c = derive_keys(self.ephemeral, self.client_ephemeral, th)
        self.client_id = client_id
        self.done = True
        return [Keys(send=p2c, receive=c2p), Established(client_id)]


class ClientHandshake:
    '''a trusted client's side of the connect handshake

    identity: the client's private key; pilot_identity: the stored pilot
    identity public key. A pilot that cannot prove that identity raises the
    identity alert: the client never accepts a new pilot identity here.
    '''

    def __init__(self, identity, pilot_identity):
        self.identity = identity
        self.pilot_identity = pilot_identity
        self.accepts = (HANDSHAKE,)
        self.awaiting_confirm = False
        self.done = False

    def start(self):
        self.ephemeral = crypto.generate_key()
        self.eC = crypto.public_key_bytes(self.ephemeral.public_key())
        return [Send(HANDSHAKE, message(CONNECT_HELLO, bytes([PROTOCOL_VERSION]), self.eC))]

    def receive(self, record_type, body):
        if self.awaiting_confirm or self.done or record_type not in self.accepts:
            raise Alert(PROTOCOL, f'unexpected record type {record_type} during handshake')
        eP, sigP = fields(body, CONNECT_PILOT, K, S)
        pilot_ephemeral = load_ephemeral(eP)
        if not crypto.verify(self.pilot_identity, sigP, pilot_signed(self.eC, eP)):
            raise Alert(IDENTITY, 'pilot identity changed')
        pilot_fpr = crypto.fingerprint(self.pilot_identity)
        th = connect_transcript(self.eC, eP, pilot_fpr, crypto.fingerprint(self.identity.public_key()))
        sigC = crypto.sign(self.identity, th)
        c2p, p2c = derive_keys(self.ephemeral, pilot_ephemeral, th)
        self.awaiting_confirm = True
        client_id = crypto.client_id(self.identity.public_key())
        return [Send(HANDSHAKE, message(CONNECT_CLIENT, client_id, sigC)), Keys(send=c2p, receive=p2c)]

    def confirmed(self):
        '''the pilot's first DATA record decrypted: the keys match'''
        self.awaiting_confirm = False
        self.done = True
        return [Established(crypto.fingerprint(self.pilot_identity))]
