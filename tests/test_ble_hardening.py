"""
The BLE transport fails safely on anything but a well-formed, in-order,
authentic stream (spec #3): every failure sends the right alert and both
sides close. Runs the real bridge on the in-memory link, tampering with
packets in flight through the link's wire hook.
"""
import pytest

pytest.importorskip('cryptography')

from ble import handshake, record
from test_ble_connect import KEY, Pilot, RawConnection, connected, refused


@pytest.fixture
def pilot(real_server):
    return Pilot(real_server, trusted=[KEY])


def alert_from_pilot(pilot, raw):
    '''the alert the pilot sent this raw connection before closing it'''
    pilot.pump(lambda: raw.connection.closed, raw.connection.poll)
    pilot.pump(lambda: raw.connection.peer not in pilot.link.connections)  # the pilot closed too
    kind, body = raw.records()[-1]
    assert kind == record.ALERT
    return record.Alert.from_body(body)


def send_hello(pilot, raw):
    client = handshake.ClientHandshake(KEY, pilot.identity)
    [hello] = client.start()
    raw.send(record.encode(hello.record_type, hello.body))
    pilot.pump(lambda: raw.records(), raw.connection.poll)
    return client


# -- handshake timeout ----------------------------------------------------

def test_a_silent_connection_gets_the_timeout_alert_after_10_s(pilot):
    raw = RawConnection(pilot)
    pilot.clock.t += 9.9
    for _ in range(5):
        pilot.poll()
        raw.connection.poll()
    assert not raw.connection.closed
    pilot.clock.t += .2
    assert alert_from_pilot(pilot, raw).name == 'timeout'


def test_a_handshake_stalled_after_the_hello_times_out(pilot):
    raw = RawConnection(pilot)
    send_hello(pilot, raw)
    pilot.clock.t += 10.1
    assert alert_from_pilot(pilot, raw).name == 'timeout'


def test_a_handshake_finished_after_10_s_is_too_late(pilot):
    raw = RawConnection(pilot)
    client = send_hello(pilot, raw)
    [(_kind, pilot_message)] = raw.records()
    events = client.receive(record.HANDSHAKE, pilot_message)
    pilot.clock.t += 10.1
    raw.send(record.encode(record.HANDSHAKE, events[0].body))  # CONNECT_CLIENT, late
    assert alert_from_pilot(pilot, raw).name == 'timeout'
    assert not any(session.established for session in pilot.bridge.sessions)


# -- protocol version -----------------------------------------------------

@pytest.mark.parametrize('version', [0, 2, 0xff])
def test_a_hello_with_another_protocol_version_gets_the_version_alert(pilot, version):
    raw = RawConnection(pilot)
    [hello] = handshake.ClientHandshake(KEY, pilot.identity).start()
    body = hello.body[:1] + bytes([version]) + hello.body[2:]
    raw.send(record.encode(record.HANDSHAKE, body))
    alert = alert_from_pilot(pilot, raw)
    assert alert.name == 'version'
    assert [kind for kind, _body in raw.records()] == [record.ALERT]


def test_a_future_hello_of_another_length_still_gets_the_version_alert(pilot):
    # a later version may change the hello's fields; the version byte comes first
    raw = RawConnection(pilot)
    raw.send(record.encode(record.HANDSHAKE, bytes([handshake.CONNECT_HELLO, 2]) + bytes(100)))
    assert alert_from_pilot(pilot, raw).name == 'version'


def test_a_malformed_hello_is_a_protocol_error(pilot):
    raw = RawConnection(pilot)
    [hello] = handshake.ClientHandshake(KEY, pilot.identity).start()
    raw.send(record.encode(record.HANDSHAKE, hello.body[:-1]))
    assert alert_from_pilot(pilot, raw).name == 'protocol'


def test_the_reference_client_reports_the_version_alert(pilot):
    def version_2(packet):
        if packet[2] == record.HANDSHAKE and packet[4] == handshake.CONNECT_HELLO:
            packet = packet[:5] + bytes([2]) + packet[6:]
        return [packet]

    client = pilot.client(KEY, mtu=185, wire=version_2)
    assert refused(pilot, client).name == 'version'
    assert not client.established


# -- unknown record types and flags ---------------------------------------

@pytest.mark.parametrize('record_type', [0x00, 0x05, 0xff])
def test_an_unknown_record_type_is_a_protocol_error(pilot, record_type):
    raw = RawConnection(pilot)
    raw.send(record.encode(record_type, b'x'))
    assert alert_from_pilot(pilot, raw).name == 'protocol'


@pytest.mark.parametrize('flags', [record.FLAG_COMPRESSED, 0x02, 0x80])
def test_a_hello_with_a_flag_set_is_a_protocol_error(pilot, flags):
    raw = RawConnection(pilot)
    [hello] = handshake.ClientHandshake(KEY, pilot.identity).start()
    raw.send(record.encode(record.HANDSHAKE, hello.body, flags=flags))
    assert alert_from_pilot(pilot, raw).name == 'protocol'


# -- tampering, replay, reordering and dropping in flight ----------------

class RecordWire:
    '''a wire hook that works on whole records instead of packets

    transform(n, data) gets the n-th DATA record (0-based, header included)
    and returns the records to deliver in its place; other records pass.
    '''

    def __init__(self, transform):
        self.transform = transform
        self.buffer = bytearray()
        self.data_records = 0

    def __call__(self, packet):
        self.buffer += packet
        out = []
        while len(self.buffer) >= 2:
            size = 2 + int.from_bytes(self.buffer[:2], 'big')
            if len(self.buffer) < size:
                break
            data = bytes(self.buffer[:size])
            del self.buffer[:size]
            if data[2] == record.DATA:
                out += self.transform(self.data_records, data)
                self.data_records += 1
            else:
                out.append(data)
        return [b''.join(out)] if out else []


def flip(data, i):
    return data[:i] + bytes([data[i] ^ 1]) + data[i + 1:]


def on_record(n, change):
    '''a transform that changes only the n-th DATA record'''
    return lambda i, data: change(data) if i == n else [data]


LONG_LINE = 'ap.enabled=' + ' ' * 1500 + 'true\n'  # two DATA records


def sent_with(pilot, transform, line=LONG_LINE):
    '''a connected client sends line through transform; returns the alert that ended it'''
    client = connected(pilot, wire=RecordWire(transform))
    client.write(line)
    client.flush()
    return refused(pilot, client)


def test_a_changed_byte_of_ciphertext_gets_the_decrypt_alert(pilot, real_server):
    alert = sent_with(pilot, on_record(0, lambda d: [flip(d, 10)]), line='ap.enabled=true\n')
    assert alert.name == 'decrypt'
    tcp = real_server.raw_client()
    tcp.watch('ap.enabled')
    pilot.pump(lambda: 'ap.enabled' in tcp.values, tcp.receive)
    assert tcp.values['ap.enabled'] is False  # nothing reached the server


def test_a_changed_tag_gets_the_decrypt_alert(pilot):
    assert sent_with(pilot, on_record(0, lambda d: [flip(d, len(d) - 1)])).name == 'decrypt'


def test_a_changed_record_type_gets_the_decrypt_alert(pilot):
    # the header is the associated data: DATA relabelled SECURE_HANDSHAKE fails to open
    def relabel(d):
        return [d[:2] + bytes([record.SECURE_HANDSHAKE]) + d[3:]]
    assert sent_with(pilot, on_record(0, relabel)).name == 'decrypt'


def test_a_shortened_record_gets_the_decrypt_alert(pilot):
    def shorten(d):
        return [(len(d) - 3).to_bytes(2, 'big') + d[2:-1]]
    assert sent_with(pilot, on_record(0, shorten)).name == 'decrypt'


@pytest.mark.parametrize('flags', [record.FLAG_COMPRESSED, 0x40])
def test_a_flag_set_on_a_data_record_is_a_protocol_error(pilot, flags):
    def set_flag(d):
        return [d[:3] + bytes([flags]) + d[4:]]
    assert sent_with(pilot, on_record(0, set_flag)).name == 'protocol'


def test_a_replayed_record_gets_the_decrypt_alert(pilot):
    assert sent_with(pilot, on_record(0, lambda d: [d, d])).name == 'decrypt'


def test_reordered_records_get_the_decrypt_alert(pilot):
    held = []

    def swap(i, data):
        if i == 0:
            held.append(data)
            return []
        if i == 1:
            return [data] + held
        return [data]

    assert sent_with(pilot, swap).name == 'decrypt'


def test_a_dropped_record_gets_the_decrypt_alert(pilot):
    assert sent_with(pilot, on_record(0, lambda d: [])).name == 'decrypt'


def test_a_plaintext_handshake_record_after_the_handshake_is_a_protocol_error(pilot):
    hello = handshake.ClientHandshake(KEY, pilot.identity).start()[0]
    injected = record.encode(hello.record_type, hello.body)
    assert sent_with(pilot, on_record(0, lambda d: [injected, d])).name == 'protocol'


def test_a_changed_confirmation_from_the_pilot_is_refused_by_the_client(pilot):
    client = pilot.client(KEY)
    pilot.link.connections[-1].wire = RecordWire(on_record(0, lambda d: [flip(d, 5)]))
    alert = refused(pilot, client)
    assert alert.name == 'decrypt'
    assert alert is client.channel.alert_sent  # the client sent it
    assert not client.established


def test_a_record_replayed_to_the_client_gets_the_decrypt_alert(pilot):
    client = pilot.client(KEY)
    pilot.link.connections[-1].wire = RecordWire(on_record(0, lambda d: [d, d]))
    alert = refused(pilot, client)
    assert alert.name == 'decrypt'
    assert client.established  # the first copy confirmed the keys


def test_an_earlier_session_replayed_is_not_trusted(pilot, real_server):
    recorded = []
    client = connected(pilot, wire=lambda p: recorded.append(p) or [p])
    client.write('ap.enabled=true\n')
    client.flush()
    tcp = real_server.raw_client()
    tcp.watch('ap.enabled')
    pilot.pump(lambda: tcp.values.get('ap.enabled') is True, tcp.receive)
    tcp.set('ap.enabled', False)
    pilot.pump(lambda: tcp.values.get('ap.enabled') is False, tcp.receive)

    raw = RawConnection(pilot)
    raw.send(b''.join(recorded))  # the new pilot ephemeral key does not match the signature
    assert alert_from_pilot(pilot, raw).name == 'not-trusted'
    tcp.receive()
    assert tcp.values['ap.enabled'] is False
