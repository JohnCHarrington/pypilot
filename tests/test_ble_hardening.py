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
    pilot.pump(lambda: not pilot.link.connections)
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
