"""
Several BLE clients at once, up to ble.max_clients: each has its own
server connection, the pilot advertises only while below the cap, and
ble.status says whether it is advertising and how many clients are
connected.
"""
import pytest

pytest.importorskip('cryptography')

from ble_helpers import KEY, Lines, connected

from ble.trust_store import fingerprint


def watching(pilot, client, name):
    lines = Lines(client)
    client.write('watch={"' + name + '": true}\n')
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


# -- what the pilot advertises and serves in INFO ------------------------------

def test_the_link_advertises_ble_name_and_the_fingerprint_prefix_and_serves_info(pilot, real_server):
    fpr = fingerprint(pilot.identity)
    name = pilot.bridge.name.value
    assert pilot.link.name == name
    assert pilot.link.fingerprint_prefix == fpr[:4]  # the scan response's service data
    assert pilot.link.info == bytes([1]) + fpr + name.encode('utf-8')  # version | fingerprint | name


def test_renaming_the_pilot_at_runtime_is_applied_to_the_link(pilot, real_server):
    tcp = real_server.raw_client()
    tcp.set('ble.name', 'Mōana II')
    pilot.pump(lambda: pilot.link.name == 'Mōana II', tcp.receive)
    assert pilot.link.info == bytes([1]) + fingerprint(pilot.identity) + 'Mōana II'.encode()
    assert pilot.link.is_open and pilot.link.advertising


def test_a_name_too_long_for_info_is_cut_at_a_character_to_fit_one_attribute(pilot, real_server):
    tcp = real_server.raw_client()
    tcp.set('ble.name', 'ā' * 300)  # 600 bytes of UTF-8
    pilot.pump(lambda: pilot.link.name == 'ā' * 300, tcp.receive)
    assert len(pilot.link.info) == 511  # 512 would split the 240th character
    assert pilot.link.info[33:].decode('utf-8') == 'ā' * 239
