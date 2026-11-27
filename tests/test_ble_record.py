"""
The BLE record layer's wire format, checked against the spec (#3) with
independent constructions of the expected bytes.
"""
import pytest

pytest.importorskip('cryptography')

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ble import record


def test_plain_record_header_counts_type_flags_and_body():
    assert record.encode(record.ALERT, bytes([3]) + b'x') == bytes.fromhex('0004 04 00 03') + b'x'


def test_encrypted_records_use_the_implicit_counter_nonce_and_header_as_aad():
    c2p, p2c = bytes(range(32)), bytes(range(32, 64))
    sender = record.RecordLayer()
    sender.set_keys(c2p, p2c)
    sender.write_data(b'')
    sender.write_data(b'ap.enabled=true\n')

    first = bytes.fromhex('0012 03 00')  # 2 + 16-byte tag
    second = bytes.fromhex('0022 03 00')  # 2 + 16 bytes + tag
    aead = AESGCM(c2p)
    expected = (first + aead.encrypt(bytes(12), b'', first) +
                second + aead.encrypt(bytes(11) + b'\x01', b'ap.enabled=true\n', second))
    assert bytes(sender.out) == expected

    receiver = record.RecordLayer()
    receiver.set_keys(p2c, c2p)
    assert list(receiver.receive(expected)) == [(record.DATA, b''), (record.DATA, b'ap.enabled=true\n')]


def test_records_split_across_packets_are_reassembled():
    layer = record.RecordLayer()
    layer.write(record.HANDSHAKE, bytes(range(100)))
    layer.write(record.HANDSHAKE, b'second')
    stream = bytes(layer.out)
    receiver = record.RecordLayer()
    got = []
    for i in range(0, len(stream), 7):
        got += list(receiver.receive(stream[i:i + 7]))
    assert got == [(record.HANDSHAKE, bytes(range(100))), (record.HANDSHAKE, b'second')]


def test_data_is_cut_into_records_of_at_most_1024_bytes():
    layer = record.RecordLayer()
    layer.set_keys(bytes(32), bytes(32))
    layer.write_data(bytes(2500))
    receiver = record.RecordLayer()
    receiver.set_keys(bytes(32), bytes(32))
    sizes = [len(body) for _t, body in receiver.receive(bytes(layer.out))]
    assert sizes == [1024, 1024, 452]
