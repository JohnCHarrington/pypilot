"""
Seeing who has access and revoking trust: ble.trust.clients, ble.sessions and
ble.trust.revoke, observed by a LAN TCP client and trusted BLE clients on the
in-memory link, through the real bridge and a real in-process pypilot server.
"""
import pytest

pytest.importorskip('cryptography')

from test_ble_connect import Lines, Pilot, new_key


class WallClock:
    '''the wall clock for when trusted / last connected; moves only when told'''

    def __init__(self, t=1700000000.0):
        self.t = t

    def __call__(self):
        return self.t


PHONE, TABLET = new_key(), new_key()


@pytest.fixture
def pilot(real_server):
    pilot = Pilot(real_server)
    pilot.now = WallClock()
    pilot.bridge.access.wall_clock = pilot.now
    store = pilot.bridge.trust_store  # added directly, as an approved trust request does
    pilot.phone_id = store.add_client(PHONE.public_key(), name='phone "1"\nerror=x',
                                      address='AA:BB:CC:DD:EE:01', now=100.0)
    pilot.tablet_id = store.add_client(TABLET.public_key(), name='tablet',
                                       address='AA:BB:CC:DD:EE:02', now=200.0)
    return pilot


def watching(pilot, real_server, *names):
    tcp = real_server.raw_client()
    tcp.watch(*names)
    pilot.pump(lambda: all(name in tcp.values for name in names), tcp.receive)
    return tcp


def connect(pilot, key):
    client = pilot.client(key)
    pilot.pump(lambda: client.established, client.poll)
    return client


def by_id(clients):
    return {c['id']: c for c in clients}


def test_trusted_clients_are_listed_with_name_address_and_when_trusted(pilot, real_server):
    tcp = watching(pilot, real_server, 'ble.trust.clients')
    pilot.pump(lambda: len(tcp.values['ble.trust.clients']) == 2, tcp.receive)
    clients = by_id(tcp.values['ble.trust.clients'])
    assert clients[pilot.phone_id] == {'id': pilot.phone_id, 'name': 'phone "1"\nerror=x',
                                       'address': 'AA:BB:CC:DD:EE:01',
                                       'trusted': 100.0, 'last_connected': None}
    assert clients[pilot.tablet_id]['name'] == 'tablet'
    assert not tcp.errors and not [l for l in tcp.lines if l.startswith('error=')]


def test_last_connected_updates_on_each_connection(pilot, real_server):
    tcp = watching(pilot, real_server, 'ble.trust.clients')
    pilot.now.t = 1700000500.0
    first = connect(pilot, PHONE)
    pilot.pump(lambda: by_id(tcp.values['ble.trust.clients'])[pilot.phone_id]['last_connected']
               == 1700000500.0, tcp.receive)
    first.close()
    pilot.pump(lambda: not pilot.bridge.sessions)

    pilot.now.t = 1700000900.0
    connect(pilot, PHONE)
    pilot.pump(lambda: by_id(tcp.values['ble.trust.clients'])[pilot.phone_id]['last_connected']
               == 1700000900.0, tcp.receive)
    assert by_id(tcp.values['ble.trust.clients'])[pilot.tablet_id]['last_connected'] is None

    from ble.trust_store import TrustStore  # kept across restarts
    assert TrustStore.load_or_create(pilot.store_path).clients[pilot.phone_id]['last_connected'] \
        == 1700000900.0


def test_sessions_lists_the_connected_clients_ids_and_names(pilot, real_server):
    tcp = watching(pilot, real_server, 'ble.sessions')
    assert tcp.values['ble.sessions'] == []
    phone = connect(pilot, PHONE)
    tablet = connect(pilot, TABLET)
    expected = [{'id': pilot.phone_id, 'name': 'phone "1"\nerror=x'},
                {'id': pilot.tablet_id, 'name': 'tablet'}]
    pilot.pump(lambda: tcp.values['ble.sessions'] == expected, tcp.receive)

    phone.close()
    pilot.pump(lambda: tcp.values['ble.sessions'] == expected[1:], tcp.receive)
    tablet.close()
    pilot.pump(lambda: tcp.values['ble.sessions'] == [], tcp.receive)


def test_revoking_closes_that_clients_session_and_its_next_connection_is_not_trusted(
        pilot, real_server):
    tablet = connect(pilot, TABLET)
    tablet_lines = Lines(tablet)
    tablet.write('watch={"ble.trust.clients": true}\n')
    tablet.flush()
    pilot.pump(lambda: tablet_lines.lines, tablet_lines)
    phone = connect(pilot, PHONE)

    tcp = real_server.raw_client()  # any LAN client may revoke
    tcp.set('ble.trust.revoke', pilot.phone_id)
    pilot.pump(lambda: phone.closed, phone.poll)
    assert phone.alert.name == 'revoked'

    again = pilot.client(PHONE)
    pilot.pump(lambda: again.closed, again.poll)
    assert again.alert.name == 'not-trusted' and not again.established

    # the tablet is unaffected: still connected, still trusted, and sees the change
    tablet_lines.lines.clear()
    pilot.pump(lambda: any(l.startswith('ble.trust.clients=') and pilot.phone_id not in l
                           for l in tablet_lines.lines), tablet_lines)
    assert not tablet.closed and tablet.established
    assert [c['id'] for c in tcp_list(pilot, real_server)] == [pilot.tablet_id]
    tablet.write('ap.enabled=true\n')
    tablet.flush()
    owner = pilot.autopilot.values.values['ap.enabled']
    pilot.pump(lambda: owner.value is True, tablet.poll)


def tcp_list(pilot, real_server):
    return watching(pilot, real_server, 'ble.trust.clients').values['ble.trust.clients']


def test_a_trusted_ble_client_can_revoke_another(pilot):
    tablet = connect(pilot, TABLET)
    phone = connect(pilot, PHONE)
    tablet.write('ble.trust.revoke="' + pilot.phone_id + '"\n')
    tablet.flush()
    pilot.pump(lambda: phone.closed, phone.poll, tablet.poll)
    assert phone.alert.name == 'revoked'
    assert not tablet.closed
    assert pilot.phone_id not in pilot.bridge.trust_store.clients


def test_revoking_an_unknown_id_changes_nothing(pilot, real_server):
    phone = connect(pilot, PHONE)
    tcp = watching(pilot, real_server, 'ble.trust.clients')
    tcp.set('ble.trust.revoke', '00' * 16)
    tcp.set('ble.trust.revoke', {'not': 'an id'})
    tcp.set('ble.trust.revoke', 'ab')
    probe = pilot.client(TABLET)
    pilot.pump(lambda: probe.established, probe.poll, phone.poll)
    assert not phone.closed
    assert len(tcp_list(pilot, real_server)) == 2
