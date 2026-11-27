"""The BLE record layer: records over an ordered byte stream, sealed with AES-GCM.

Wire format (spec #3). Each direction is one ordered byte stream; packet
boundaries mean nothing. A record is

    length (2, big-endian, counts type + flags + body) | type (1) | flags (1) | body

and the stream is cut into packets of at most MTU - 3 bytes.

  HANDSHAKE (1)         plaintext handshake message
  SECURE_HANDSHAKE (2)  encrypted handshake message
  DATA (3)              encrypted chunk of the pypilot protocol byte stream,
                        at most 1024 bytes of plaintext; lines may span records
  ALERT (4)             plaintext: code (1) then optional UTF-8 detail; the
                        sender closes the connection after it

Flags: bit 0 is reserved for compression; every flag must be 0 in version 1.
Encrypted records use AES-256-GCM with one key per direction, nonce = 4 zero
bytes | 64-bit big-endian counter (from 0, +1 per encrypted record, never
sent), and the 4-byte header as associated data.

RecordLayer is the pure part (bytes in, records out, and back). RecordChannel
binds one to a link Connection and handles alerts and closing.
"""
import struct

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .link import payload_size

HANDSHAKE = 0x01
SECURE_HANDSHAKE = 0x02
DATA = 0x03
ALERT = 0x04
RECORD_TYPES = (HANDSHAKE, SECURE_HANDSHAKE, DATA, ALERT)
ENCRYPTED = (SECURE_HANDSHAKE, DATA)

FLAG_COMPRESSED = 0x01  # reserved; must be 0 in version 1

HEADER_SIZE = 4
TAG_SIZE = 16
MAX_DATA = 1024
MAX_LENGTH = 2 + MAX_DATA + TAG_SIZE  # nothing we send or accept is longer

ALERT_NAMES = {
    1: 'protocol', 2: 'version', 3: 'not-trusted', 4: 'identity', 5: 'busy',
    6: 'rate-limited', 7: 'ignored', 8: 'expired', 9: 'trust-failed', 10: 'timeout',
    11: 'decrypt', 12: 'revoked', 13: 'overload', 14: 'internal',
}
ALERT_CODES = {name: code for code, name in ALERT_NAMES.items()}
PROTOCOL, VERSION, NOT_TRUSTED, IDENTITY, BUSY, RATE_LIMITED, IGNORED, EXPIRED, \
    TRUST_FAILED, TIMEOUT, DECRYPT, REVOKED, OVERLOAD, INTERNAL = range(1, 15)


class Alert(Exception):
    '''a failure that ends the connection with this alert code'''

    def __init__(self, code, detail=''):
        super().__init__(code, detail)
        self.code = code
        self.detail = detail

    @property
    def name(self):
        return ALERT_NAMES.get(self.code, f'unknown-{self.code}')

    def body(self):
        return bytes([self.code]) + self.detail.encode()[:200]

    @classmethod
    def from_body(cls, body):
        code = body[0] if body else 0
        return cls(code, bytes(body[1:]).decode(errors='replace'))

    def __str__(self):
        return self.name + (': ' + self.detail if self.detail else '')


def encode(record_type, body, flags=0):
    '''one record as bytes (body already sealed if the type is encrypted)'''
    return header(record_type, flags, len(body)) + bytes(body)


def header(record_type, flags, body_size):
    return struct.pack('>HBB', body_size + 2, record_type, flags)


class Decoder:
    '''splits a byte stream into (header, type, flags, body) records, checking type and flags'''

    def __init__(self):
        self.buffer = bytearray()

    def feed(self, data):
        self.buffer += data

    def records(self):
        while len(self.buffer) >= 2:
            length = struct.unpack_from('>H', self.buffer)[0]
            if length < 2 or length > MAX_LENGTH:
                raise Alert(PROTOCOL, f'bad record length {length}')
            if len(self.buffer) < 2 + length:
                return
            head = bytes(self.buffer[:HEADER_SIZE])
            body = bytes(self.buffer[HEADER_SIZE:2 + length])
            del self.buffer[:2 + length]
            record_type, flags = head[2], head[3]
            if record_type not in RECORD_TYPES:
                raise Alert(PROTOCOL, f'unknown record type {record_type}')
            if flags:
                raise Alert(PROTOCOL, f'unsupported flags {flags:#x}')
            yield head, record_type, flags, body


class Cipher:
    '''AES-256-GCM in one direction with the implicit 64-bit counter'''

    def __init__(self, key):
        self.aead = AESGCM(key)
        self.counter = 0

    def nonce(self):
        nonce = bytes(4) + self.counter.to_bytes(8, 'big')
        self.counter += 1
        return nonce

    def seal(self, record_type, plaintext):
        head = header(record_type, 0, len(plaintext) + TAG_SIZE)
        return head + self.aead.encrypt(self.nonce(), bytes(plaintext), head)

    def open(self, head, body):
        try:
            return self.aead.decrypt(self.nonce(), body, head)
        except InvalidTag:
            raise Alert(DECRYPT, 'record failed to authenticate') from None


class RecordLayer:
    '''records to bytes and back; encrypts once keys are set'''

    def __init__(self):
        self.decoder = Decoder()
        self.sender = None
        self.receiver = None
        self.out = bytearray()  # encoded records not yet handed to the link

    def set_keys(self, send_key, receive_key):
        self.sender = Cipher(send_key)
        self.receiver = Cipher(receive_key)

    @property
    def encrypted(self):
        return self.sender is not None

    def write(self, record_type, body=b''):
        if record_type in ENCRYPTED:
            if not self.sender:
                raise Alert(INTERNAL, 'no keys to encrypt with')
            if len(body) > MAX_DATA:
                raise ValueError('record body too long')
            self.out += self.sender.seal(record_type, body)
        else:
            self.out += encode(record_type, body)

    def write_data(self, data):
        '''DATA records carrying data, at most MAX_DATA bytes each; b'' sends one empty record'''
        data = bytes(data)
        if not data:
            self.write(DATA)
        for i in range(0, len(data), MAX_DATA):
            self.write(DATA, data[i:i + MAX_DATA])

    def receive(self, data):
        '''yield (type, body) for each complete record, decrypted

        A generator, so keys set while handling one record apply to the next.
        '''
        self.decoder.feed(data)
        for head, record_type, _flags, body in self.decoder.records():
            if record_type in ENCRYPTED:
                if not self.receiver:
                    raise Alert(PROTOCOL, 'encrypted record before keys')
                body = self.receiver.open(head, body)
            yield record_type, body

    def flush(self, connection):
        '''hand pending output to the connection until it is backed up'''
        size = payload_size(connection.mtu)
        while self.out:
            packet = bytes(self.out[:size])
            if not connection.send(packet):
                return
            del self.out[:len(packet)]


class RecordChannel:
    '''a RecordLayer on a link Connection, used by the pilot's session and the reference client

    on_record(type, body) is called for each record that is not an ALERT; it
    may raise Alert to end the connection. A received ALERT is kept in
    alert_received and closes the connection. abort(alert) sends an alert,
    stops reading, and closes once it has been flushed to the link.
    '''

    def __init__(self, connection, on_record, on_closed=lambda: None):
        self.connection = connection
        self.layer = RecordLayer()
        self.on_record = on_record
        self.on_closed = on_closed
        self.alert_sent = None
        self.alert_received = None
        self.closing = False
        self.closed = False
        connection.on_receive = self._receive
        connection.on_close = self._peer_closed

    @property
    def alert(self):
        '''the alert that ended (or is ending) the connection, either side's'''
        return self.alert_sent or self.alert_received

    def set_keys(self, send_key, receive_key):
        self.layer.set_keys(send_key, receive_key)

    def write(self, record_type, body=b''):
        if not self.closing:
            self.layer.write(record_type, body)

    def write_data(self, data):
        if not self.closing:
            self.layer.write_data(data)

    @property
    def pending(self):
        '''bytes written but not yet taken by the link'''
        return len(self.layer.out)

    def _receive(self, data):
        if self.closing:
            return
        try:
            for record_type, body in self.layer.receive(data):
                if record_type == ALERT:
                    self.alert_received = Alert.from_body(body)
                    self.close()
                    return
                self.on_record(record_type, body)
                if self.closing:
                    return
        except Alert as alert:
            self.abort(alert)

    def _peer_closed(self):
        self.closing = True
        self._closed()

    def abort(self, alert):
        if self.closing:
            return
        self.layer.write(ALERT, alert.body())
        self.alert_sent = alert
        self.closing = True
        self.flush()

    def flush(self):
        if self.closed:
            return
        self.layer.flush(self.connection)
        if self.closing and not self.layer.out:
            self.close()

    def poll(self):
        self.connection.poll()
        self.flush()

    def close(self):
        self.closing = True
        if not self.closed:
            self.connection.close()
            self._closed()

    def _closed(self):
        if not self.closed:
            self.closed = True
            self.on_closed()
