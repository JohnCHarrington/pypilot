"""The trust request exchange (spec #3) as pure state machines, one per role.

Modelled on BLE LE Secure Connections passkey entry. Same event model as
handshake.py: receive(record_type, body) returns Send / Keys / Established
events and failures raise record.Alert.

Messages (one message-type byte, then the fields):

  TRUST_HELLO   0x10  HANDSHAKE         version (1) | eC (65) | name (0-32 bytes UTF-8)
  TRUST_PENDING 0x11  HANDSHAKE         eP (65) | seconds until expiry (2, big-endian)
  TRUST_COMMIT  0x12  HANDSHAKE         round i (1) | commitment (16)
  TRUST_REVEAL  0x13  HANDSHAKE         round i (1) | nonce (16)
  TRUST_PILOT   0x14  SECURE_HANDSHAKE  pilot identity public key (65) | signature over TH (64)
  TRUST_CLIENT  0x15  SECURE_HANDSHAKE  client public key (65) | signature over TH (64)

The 6-digit trust code's value (< 2**20) gives the bits r0..r19, r_i =
(code >> i) & 1. Round i: the client sends TRUST_COMMIT(i, Cc), the pilot
TRUST_COMMIT(i, Cp), the client TRUST_REVEAL(i, Nc) (the pilot checks it
against Cc), the pilot TRUST_REVEAL(i, Np) (the client checks it against Cp):

  C = HMAC-SHA-256(key = nonce, own eph | peer eph | (0x80 | r_i))[:16]

with a new random 16-byte nonce per side per round. Any mismatch is the
trust-failed alert. TH = SHA-256 of every HANDSHAKE body above, in order
(TRUST_HELLO to the last TRUST_REVEAL); keys = HKDF-SHA-256(ECDH(eC, eP),
salt TH, info "pypilot-ble trust c2p v1" / "pypilot-ble trust p2c v1").
Signatures are over the 32-byte TH, as in the connect handshake. After
TRUST_CLIENT the pilot sends an empty DATA record, as after a connect.
"""
import hashlib
import hmac
import os

from . import crypto
from .handshake import (
    PROTOCOL_VERSION,
    TRUST_CLIENT,
    TRUST_COMMIT,
    TRUST_HELLO,
    TRUST_PENDING,
    TRUST_PILOT,
    TRUST_REVEAL,
    Established,
    Keys,
    Send,
    derive_keys,
    fields,
    load_ephemeral,
    message,
)
from .record import HANDSHAKE, PROTOCOL, SECURE_HANDSHAKE, TRUST_FAILED, VERSION, Alert

ROUNDS = 20
NONCE_SIZE = 16
COMMITMENT_SIZE = 16
MAX_NAME = 32
C2P_INFO = b'pypilot-ble trust c2p v1'
P2C_INFO = b'pypilot-ble trust p2c v1'

K, S = crypto.PUBLIC_KEY_SIZE, crypto.SIGNATURE_SIZE


def commitment(nonce, own_ephemeral, peer_ephemeral, bit):
    mac = hmac.new(nonce, own_ephemeral + peer_ephemeral + bytes([0x80 | bit]), hashlib.sha256)
    return mac.digest()[:COMMITMENT_SIZE]


def code_bits(code):
    '''the bits r0..r19 of a trust code ('123456' or 123456)'''
    value = int(code)
    if not 0 <= value < 10 ** 6:
        raise ValueError('a trust code has 6 digits')
    return [(value >> i) & 1 for i in range(ROUNDS)]


def hello_message(eC, name):
    return message(TRUST_HELLO, bytes([PROTOCOL_VERSION]), eC, name)


def parse_hello(body):
    '''(eC, name) from a TRUST_HELLO body, or raise the alert'''
    if len(body) >= 2 and body[0] == TRUST_HELLO and body[1] != PROTOCOL_VERSION:
        raise Alert(VERSION, f'protocol version {body[1]} not supported, need {PROTOCOL_VERSION}')
    if len(body) < 2 + K or len(body) > 2 + K + MAX_NAME:
        raise Alert(PROTOCOL, 'malformed trust hello')
    try:
        name = bytes(body[2 + K:]).decode('utf-8')
    except UnicodeDecodeError:
        raise Alert(PROTOCOL, 'client name is not UTF-8') from None
    return bytes(body[2:2 + K]), name


def round_fields(body, kind, expected_round, size):
    i, value = fields(body, kind, 1, size)
    if i[0] != expected_round:
        raise Alert(PROTOCOL, f'trust round {i[0]}, expected {expected_round}')
    return value


class Transcript:
    '''TH: SHA-256 of every trust HANDSHAKE body in order'''

    def __init__(self):
        self.hash = hashlib.sha256()

    def add(self, body):
        self.hash.update(body)
        return body

    def digest(self):
        return self.hash.digest()


class PilotTrust:
    '''the pilot's side of one trust request, run inside a PilotHandshake

    Installed as PilotHandshake.hello_handlers[TRUST_HELLO] (see
    trust_manager.TrustManager.attach). begin(name) starts the trust request
    or raises the refusal alert; it returns a request with .code (6 digits),
    .expiry (seconds), .deadline (on the session's clock: the handshake
    becomes the session's deadline, see session.py), .code_entered() when the client starts the rounds
    (raises the expired alert if the code is too old), .failed() for a
    failed code check and
    .trusted(public_key) -> client id bytes once the client proved the code
    and its key.
    '''

    def __init__(self, handshake, begin):
        self.handshake = handshake
        self.begin = begin
        self.transcript = Transcript()
        self.request = None

    def hello(self, body):
        eC, name = parse_hello(body)
        self.client_ephemeral = load_ephemeral(eC)
        self.eC = eC
        self.request = self.begin(name)
        self.transcript.add(bytes(body))
        self.bits = code_bits(self.request.code)
        self.ephemeral = crypto.generate_key()
        self.eP = crypto.public_key_bytes(self.ephemeral.public_key())
        self.round = 0
        self.handshake.deadline = self.request.deadline  # the user types the code; the rounds must end by then
        self.handshake.state = self._commit
        self.handshake.accepts = (HANDSHAKE,)
        pending = message(TRUST_PENDING, self.eP, self.request.expiry.to_bytes(2, 'big'))
        return [Send(HANDSHAKE, self.transcript.add(pending))]

    def _commit(self, record_type, body):
        self.client_commitment = round_fields(body, TRUST_COMMIT, self.round, COMMITMENT_SIZE)
        if self.round == 0:
            self.request.code_entered()  # raises expired once the code is too old
        self.transcript.add(bytes(body))
        self.nonce = os.urandom(NONCE_SIZE)
        own = commitment(self.nonce, self.eP, self.eC, self.bits[self.round])
        self.handshake.state = self._reveal
        return [Send(HANDSHAKE, self.transcript.add(message(TRUST_COMMIT, bytes([self.round]), own)))]

    def _reveal(self, record_type, body):
        nonce = round_fields(body, TRUST_REVEAL, self.round, NONCE_SIZE)
        self.transcript.add(bytes(body))
        expected = commitment(nonce, self.eC, self.eP, self.bits[self.round])
        if not hmac.compare_digest(expected, self.client_commitment):
            self.request.failed()
            raise Alert(TRUST_FAILED, 'commitment check failed')
        events = [Send(HANDSHAKE, self.transcript.add(message(TRUST_REVEAL, bytes([self.round]), self.nonce)))]
        self.round += 1
        if self.round < ROUNDS:
            self.handshake.state = self._commit
            return events
        th = self.transcript.digest()
        c2p, p2c = derive_keys(self.ephemeral, self.client_ephemeral, th, C2P_INFO, P2C_INFO)
        identity = self.handshake.identity
        pilot = message(TRUST_PILOT, crypto.public_key_bytes(identity.public_key()), crypto.sign(identity, th))
        self.handshake.state = self._client
        self.handshake.accepts = (SECURE_HANDSHAKE,)
        return events + [Keys(send=p2c, receive=c2p), Send(SECURE_HANDSHAKE, pilot)]

    def _client(self, record_type, body):
        public, signature = fields(body, TRUST_CLIENT, K, S)
        try:
            client_key = crypto.load_public_key(public)
        except ValueError:
            raise Alert(PROTOCOL, 'invalid client key') from None
        if not crypto.verify(client_key, signature, self.transcript.digest()):
            self.request.failed()
            raise Alert(TRUST_FAILED, 'client signature failed')
        client_id = self.request.trusted(client_key)
        self.handshake.client_id = client_id
        self.handshake.done = True
        return [Established(client_id)]


class ClientTrust:
    '''a new client's side of the trust request

    start() sends TRUST_HELLO. Once the pilot replies, `pending` holds the
    seconds until the code expires: ask the user for the trust code and call
    enter_code(code). When the exchange succeeds `pilot_identity` is the
    pilot identity public key, for the client to store. Same confirm step
    as handshake.ClientHandshake (awaiting_confirm / confirmed()).
    '''

    def __init__(self, identity, name):
        self.identity = identity
        self.name = name.encode('utf-8')
        if len(self.name) > MAX_NAME:
            raise ValueError(f'a client name is at most {MAX_NAME} bytes of UTF-8')
        self.transcript = Transcript()
        self.accepts = (HANDSHAKE,)
        self.state = self._pending
        self.pending = None
        self.bits = None
        self.pilot_identity = None
        self.awaiting_confirm = False
        self.done = False

    def start(self):
        self.ephemeral = crypto.generate_key()
        self.eC = crypto.public_key_bytes(self.ephemeral.public_key())
        return [Send(HANDSHAKE, self.transcript.add(hello_message(self.eC, self.name)))]

    def receive(self, record_type, body):
        if self.awaiting_confirm or self.done or not self.state or record_type not in self.accepts:
            raise Alert(PROTOCOL, f'unexpected record type {record_type} during trust request')
        return self.state(bytes(body))

    def _pending(self, body):
        eP, expiry = fields(body, TRUST_PENDING, K, 2)
        self.pilot_ephemeral = load_ephemeral(eP)
        self.eP = eP
        self.transcript.add(body)
        self.pending = int.from_bytes(expiry, 'big')
        self.state = None  # nothing more until the code is entered
        return []

    def enter_code(self, code):
        if self.pending is None or self.bits is not None:
            raise RuntimeError('the pilot is not waiting for a trust code')
        self.bits = code_bits(code)
        self.round = 0
        return self._send_commit()

    def _send_commit(self):
        self.nonce = os.urandom(NONCE_SIZE)
        own = commitment(self.nonce, self.eC, self.eP, self.bits[self.round])
        self.state = self._commit
        return [Send(HANDSHAKE, self.transcript.add(message(TRUST_COMMIT, bytes([self.round]), own)))]

    def _commit(self, body):
        self.pilot_commitment = round_fields(body, TRUST_COMMIT, self.round, COMMITMENT_SIZE)
        self.transcript.add(body)
        self.state = self._reveal
        return [Send(HANDSHAKE, self.transcript.add(message(TRUST_REVEAL, bytes([self.round]), self.nonce)))]

    def _reveal(self, body):
        nonce = round_fields(body, TRUST_REVEAL, self.round, NONCE_SIZE)
        self.transcript.add(body)
        expected = commitment(nonce, self.eP, self.eC, self.bits[self.round])
        if not hmac.compare_digest(expected, self.pilot_commitment):
            raise Alert(TRUST_FAILED, 'commitment check failed')
        self.round += 1
        if self.round < ROUNDS:
            return self._send_commit()
        th = self.transcript.digest()
        c2p, p2c = derive_keys(self.ephemeral, self.pilot_ephemeral, th, C2P_INFO, P2C_INFO)
        self.state = self._pilot
        self.accepts = (SECURE_HANDSHAKE,)
        return [Keys(send=c2p, receive=p2c)]

    def _pilot(self, body):
        public, signature = fields(body, TRUST_PILOT, K, S)
        try:
            pilot_identity = crypto.load_public_key(public)
        except ValueError:
            raise Alert(PROTOCOL, 'invalid pilot identity key') from None
        th = self.transcript.digest()
        if not crypto.verify(pilot_identity, signature, th):
            raise Alert(TRUST_FAILED, 'pilot signature failed')
        self.pilot_identity = pilot_identity
        self.state = None
        self.awaiting_confirm = True
        client = message(TRUST_CLIENT, crypto.public_key_bytes(self.identity.public_key()),
                         crypto.sign(self.identity, th))
        return [Send(SECURE_HANDSHAKE, client)]

    def confirmed(self):
        '''the pilot's first DATA record decrypted: the exchange is done'''
        self.awaiting_confirm = False
        self.done = True
        return [Established(crypto.fingerprint(self.pilot_identity))]
