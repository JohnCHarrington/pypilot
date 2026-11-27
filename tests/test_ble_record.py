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


# -- refusing what version 1 does not define ------------------------------

def decode(stream):
    decoder = record.Decoder()
    decoder.feed(stream)
    return [(t, body) for _head, t, _flags, body in decoder.records()]


def protocol_alert(stream):
    with pytest.raises(record.Alert) as raised:
        decode(stream)
    return raised.value


@pytest.mark.parametrize('record_type', [0x00, 0x05, 0x10, 0x80, 0xff])
def test_unknown_record_types_are_a_protocol_error(record_type):
    stream = bytes.fromhex('0003') + bytes([record_type, 0]) + b'x'
    assert protocol_alert(stream).name == 'protocol'


@pytest.mark.parametrize('bit', range(8))
def test_any_set_flag_bit_is_a_protocol_error(bit):
    # bit 0 is the reserved compression flag; no flag is defined in version 1
    stream = bytes.fromhex('0003 04') + bytes([1 << bit]) + bytes([1])
    assert protocol_alert(stream).name == 'protocol'


@pytest.mark.parametrize('length', [0, 1])
def test_a_length_too_short_for_type_and_flags_is_a_protocol_error(length):
    assert protocol_alert(length.to_bytes(2, 'big') + bytes(4)).name == 'protocol'


def test_a_length_longer_than_any_record_is_refused_before_it_arrives():
    # 1024 bytes of DATA + 16-byte tag + type + flags is the longest record
    longest = bytes.fromhex('0412 03 00')
    assert decode(longest + bytes(1040)) == [(record.DATA, bytes(1040))]
    assert protocol_alert(bytes.fromhex('0413 03 00')).name == 'protocol'


def test_an_incomplete_record_waits_for_more_bytes():
    assert decode(bytes.fromhex('0005 01 00') + b'ab') == []


@pytest.mark.parametrize('body_size', [0, 1, 15])
def test_an_encrypted_record_shorter_than_its_tag_fails_to_decrypt(body_size):
    receiver = record.RecordLayer()
    receiver.set_keys(bytes(32), bytes(32))
    with pytest.raises(record.Alert) as raised:
        list(receiver.receive(record.encode(record.DATA, bytes(body_size))))
    assert raised.value.name == 'decrypt'


def test_encrypted_records_before_keys_are_a_protocol_error():
    sender = record.RecordLayer()
    sender.set_keys(bytes(32), bytes(32))
    sender.write_data(b'x\n')
    with pytest.raises(record.Alert) as raised:
        list(record.RecordLayer().receive(bytes(sender.out)))
    assert raised.value.name == 'protocol'


# -- splitting into packets at every MTU -----------------------------------

class Packets:
    '''a link connection that takes every packet, checking its size'''

    def __init__(self, mtu):
        self.mtu = mtu
        self.packets = []

    def send(self, packet):
        assert len(packet) <= self.mtu - 3
        self.packets.append(bytes(packet))
        return True


def a_stream_of_records():
    layer = record.RecordLayer()
    layer.write(record.HANDSHAKE, bytes(range(130)))
    layer.set_keys(bytes(range(32)), bytes(range(32)))
    layer.write_data(b'')
    layer.write_data(bytes(i % 251 for i in range(2500)))
    layer.write(record.ALERT, bytes([record.TIMEOUT]) + b'late')
    return layer


@pytest.mark.parametrize('mtu', range(23, 518))
def test_records_are_cut_into_full_packets_and_reassembled_at_every_mtu(mtu):
    sender = a_stream_of_records()
    stream = bytes(sender.out)
    connection = Packets(mtu)
    sender.flush(connection)

    assert not sender.out
    assert b''.join(connection.packets) == stream
    assert all(len(p) == mtu - 3 for p in connection.packets[:-1])

    receiver = record.RecordLayer()
    receiver.set_keys(bytes(range(32)), bytes(range(32)))
    got = []
    for packet in connection.packets:
        got += list(receiver.receive(packet))
    assert got == [(record.HANDSHAKE, bytes(range(130))), (record.DATA, b''),
                   (record.DATA, bytes(i % 251 for i in range(1024))),
                   (record.DATA, bytes(i % 251 for i in range(1024, 2048))),
                   (record.DATA, bytes(i % 251 for i in range(2048, 2500))),
                   (record.ALERT, bytes([record.TIMEOUT]) + b'late')]


class BackedUp(Packets):
    '''takes `room` packets, then reports the link backed up'''

    def __init__(self, mtu, room):
        super().__init__(mtu)
        self.room = room

    def send(self, packet):
        if not self.room:
            return False
        self.room -= 1
        return super().send(packet)


def test_a_backed_up_link_keeps_the_rest_for_the_next_flush():
    sender = a_stream_of_records()
    stream = bytes(sender.out)
    connection = BackedUp(23, room=3)
    sender.flush(connection)
    assert len(connection.packets) == 3
    assert bytes(sender.out) == stream[3 * 20:]
    connection.room = 1000
    sender.flush(connection)
    assert b''.join(connection.packets) == stream
