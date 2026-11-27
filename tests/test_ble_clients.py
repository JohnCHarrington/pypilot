"""
Several BLE clients at once, up to ble.max_clients: each has its own
server connection, the pilot advertises only while below the cap, and
ble.status says whether it is advertising and how many clients are
connected.
"""
import pytest

pytest.importorskip('cryptography')

from test_ble_connect import KEY, Lines, connected, new_key, pilot  # noqa: F401 (fixture)


def watching(pilot, client, name):
    lines = Lines(client)
    client.write('watch={"%s": true}\n' % name)
    client.flush()
    pilot.pump(lambda: any(line.startswith(name + '=') for line in lines.lines), lines)
    return lines


def test_two_clients_each_receive_only_their_own_watches(pilot, real_server):
    phone = connected(pilot)
    remote = connected(pilot)
    phone_lines = watching(pilot, phone, 'ap.enabled')
    remote_lines = watching(pilot, remote, 'test.text')

    tcp = real_server.raw_client()
    tcp.set('ap.enabled', True)
    tcp.set('test.text', 'hello')
    pilot.pump(lambda: 'ap.enabled=true\n' in phone_lines.lines
               and 'test.text="hello"\n' in remote_lines.lines, phone_lines, remote_lines)

    assert not [line for line in phone_lines.lines if line.startswith('test.text')]
    assert not [line for line in remote_lines.lines if line.startswith('ap.enabled')]


def set_max_clients(pilot, real_server, count):
    tcp = real_server.raw_client()
    tcp.set('ble.max_clients', count)
    pilot.pump(lambda: pilot.bridge.max_clients.value == count, tcp.receive)


def test_a_connection_beyond_max_clients_gets_busy(pilot, real_server):
    set_max_clients(pilot, real_server, 2)
    first, second = connected(pilot), connected(pilot)
    extra = pilot.client(KEY)
    pilot.pump(lambda: extra.closed, extra.poll, first.poll, second.poll)
    assert extra.alert.name == 'busy'
    assert not extra.established
    assert not first.closed and not second.closed


def test_a_slot_freed_by_a_client_leaving_can_be_used_again(pilot, real_server):
    set_max_clients(pilot, real_server, 1)
    first = connected(pilot)
    first.close()
    pilot.pump(lambda: not pilot.link.connections, first.poll)
    again = connected(pilot)
    assert again.established and not again.closed


def status(pilot, real_server, expected):
    w = real_server.raw_client()
    w.watch('ble.status')
    pilot.pump(lambda: w.values.get('ble.status') == expected, w.receive)


def test_advertises_below_the_cap_and_stops_at_it(pilot, real_server):
    set_max_clients(pilot, real_server, 2)
    assert pilot.link.advertising
    status(pilot, real_server, 'advertising, 0 of 2 clients connected')

    first = connected(pilot)
    assert pilot.link.advertising
    status(pilot, real_server, 'advertising, 1 of 2 clients connected')

    second = connected(pilot)
    assert not pilot.link.advertising
    status(pilot, real_server, 'not advertising, 2 of 2 clients connected')

    second.close()
    pilot.pump(lambda: len(pilot.link.connections) == 1, second.poll, first.poll)
    assert pilot.link.advertising
    status(pilot, real_server, 'advertising, 1 of 2 clients connected')
    assert pilot.link.advertising_calls == [True, False, True]  # what the BlueZ link is told


def test_raising_the_cap_starts_advertising_again(pilot, real_server):
    set_max_clients(pilot, real_server, 1)
    connected(pilot)
    assert not pilot.link.advertising
    set_max_clients(pilot, real_server, 2)
    pilot.pump(lambda: pilot.link.advertising)
    status(pilot, real_server, 'advertising, 1 of 2 clients connected')


def test_lowering_the_cap_keeps_connected_clients(pilot, real_server):
    first, second = connected(pilot), connected(pilot)
    set_max_clients(pilot, real_server, 1)
    pilot.pump(lambda: not pilot.link.advertising, first.poll, second.poll)
    status(pilot, real_server, 'not advertising, 2 of 1 clients connected')
    assert not first.closed and not second.closed
    extra = pilot.client(KEY)
    pilot.pump(lambda: extra.closed, extra.poll)
    assert extra.alert.name == 'busy'


def test_disabling_stops_advertising(pilot, real_server):
    tcp = real_server.raw_client()
    tcp.set('ble.enabled', False)
    pilot.pump(lambda: not pilot.link.is_open, tcp.receive)
    assert not pilot.link.advertising
    assert pilot.link.advertising_calls == [True, False]
