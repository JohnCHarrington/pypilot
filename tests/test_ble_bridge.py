"""
The BLE bridge: when it starts, the ble.* values it owns, and the pilot
identity, observed through a real in-process pypilot server.
"""
import asyncio
import os
import socket
import stat
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytest.importorskip('cryptography')

from ble import bridge as ble_bridge
from ble.trust_store import TrustStore

SETTINGS = ('ble.enabled', 'ble.name', 'ble.max_clients')


class Clock:
    '''advances a little every time it is read, like a real clock but fast'''

    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        self.t += .05
        return self.t


def start_bridge(real_server):
    bridge = ble_bridge.BLEBridge(real_server.pipe_client(), clock=Clock())
    asyncio.run(bridge.setup())
    real_server.start()
    return bridge


def poll(bridge):
    return lambda: asyncio.run(bridge.poll(0))


def watcher(real_server, *names):
    client = real_server.raw_client()
    client.watch(*names)
    return client


def settle(real_server, bridge):
    real_server.pump(lambda: bridge.status.value != 'starting', poll(bridge))


# -- starting the bridge ---------------------------------------------------

def sensors(multiprocessing=True):
    server = SimpleNamespace(multiprocessing=multiprocessing)
    return SimpleNamespace(client=SimpleNamespace(server=server))


@pytest.fixture
def no_process(monkeypatch):
    start = Mock(side_effect=AssertionError('must not start the bridge process'))
    monkeypatch.setattr(ble_bridge, 'start_bridge_process', start)
    return start


@pytest.mark.parametrize('module', ['cryptography', 'dbus_next'])
def test_disabled_when_a_dependency_is_missing(module, monkeypatch, capsys, no_process):
    monkeypatch.setitem(sys.modules, module, None)  # import now raises ImportError
    ble = ble_bridge.BLE(sensors())
    ble.poll()  # the autopilot carries on polling as normal
    out = capsys.readouterr().out
    assert f'BLE: disabled, {module} failed to import' in out
    no_process.assert_not_called()


def test_disabled_without_multiprocessing(capsys, no_process):
    ble = ble_bridge.BLE(sensors(multiprocessing=False))
    ble.poll()
    assert 'BLE: disabled, server multiprocessing is off' in capsys.readouterr().out
    no_process.assert_not_called()


@pytest.mark.skipif(ble_bridge.missing_dependency() is not None, reason='BLE dependencies missing')
def test_starts_bridge_process_with_dependencies_and_multiprocessing(monkeypatch):
    start = Mock()
    monkeypatch.setattr(ble_bridge, 'start_bridge_process', start)
    s = sensors()
    ble_bridge.BLE(s)
    start.assert_called_once_with(s.client.server)


# -- ble.* values -----------------------------------------------------------

def test_settings_have_defaults_and_are_persistent_and_writable(real_server):
    bridge = start_bridge(real_server)
    w = watcher(real_server, 'values', *SETTINGS)
    real_server.pump(lambda: 'ble.max_clients' in w.values.get('values', {}) and 'ble.name' in w.values,
                     poll(bridge), w.receive)
    assert w.values['ble.enabled'] is False
    assert w.values['ble.name'] == socket.gethostname()
    assert w.values['ble.max_clients'] == 3
    for name in SETTINGS:
        info = w.values['values'][name]
        assert info.get('writable') and info.get('persistent'), name
    assert w.values['values']['ble.max_clients']['min'] == 1
    assert w.values['values']['ble.max_clients']['max'] == 5


def test_any_client_can_change_settings(real_server):
    bridge = start_bridge(real_server)
    w = watcher(real_server, *SETTINGS)
    real_server.pump(lambda: len(w.values) == len(SETTINGS), poll(bridge), w.receive)
    name = 'Skipper\'s "boat"\nerror=injected'
    w.set('ble.enabled', True)
    w.set('ble.max_clients', 5)
    w.set('ble.name', name)
    real_server.pump(lambda: w.values['ble.name'] == name and w.values['ble.max_clients'] == 5
                     and w.values['ble.enabled'] is True, poll(bridge), w.receive)
    assert not w.errors  # an awkward name is carried as JSON, not as protocol lines


def test_max_clients_stays_within_1_to_5(real_server):
    bridge = start_bridge(real_server)
    w = watcher(real_server, 'ble.max_clients')
    real_server.pump(lambda: 'ble.max_clients' in w.values, poll(bridge), w.receive)
    w.send('ble.max_clients=9', 'ble.max_clients=0', 'ble.max_clients=2')
    real_server.pump(lambda: w.values['ble.max_clients'] == 2, poll(bridge), w.receive)
    assert bridge.max_clients.value == 2


def test_status_and_identity_are_read_only(real_server):
    bridge = start_bridge(real_server)
    w = watcher(real_server, 'ble.status', 'ble.identity')
    real_server.pump(lambda: 'ble.identity' in w.values, poll(bridge), w.receive)
    w.set('ble.status', 'advertising')
    w.set('ble.identity', '00')
    real_server.pump(lambda: 'ble.identity is not writable' in w.errors, poll(bridge), w.receive)
    assert 'ble.status is not writable' in w.errors
    assert w.values['ble.status'] != 'advertising'
    assert w.values['ble.identity'] != '00'


def test_identity_is_created_on_first_start_in_the_config_dir(real_server):
    bridge = start_bridge(real_server)
    w = watcher(real_server, 'ble.identity')
    real_server.pump(lambda: 'ble.identity' in w.values, poll(bridge), w.receive)
    path = real_server.config_dir + 'ble_trust.json'
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert w.values['ble.identity'] == TrustStore.load_or_create(path).fingerprint()
    with open(path) as f:
        assert w.values['ble.identity'] not in f.read()  # only the private key is stored


def test_existing_identity_is_kept(real_server):
    path = real_server.config_dir + 'ble_trust.json'
    fingerprint = TrustStore.load_or_create(path).fingerprint()
    bridge = start_bridge(real_server)
    assert bridge.identity.value == fingerprint


# -- runtime enable and disable ---------------------------------------------

def test_disabled_by_default_and_says_why(real_server, capsys):
    bridge = start_bridge(real_server)
    settle(real_server, bridge)
    assert bridge.status.value == 'disabled'
    assert 'BLE: disabled, ble.enabled is off' in capsys.readouterr().out


def test_enabling_and_disabling_at_runtime(real_server, capsys):
    bridge = start_bridge(real_server)
    w = watcher(real_server, 'ble.status')
    settle(real_server, bridge)
    w.set('ble.enabled', True)
    real_server.pump(lambda: w.values.get('ble.status') == 'enabled', poll(bridge), w.receive)
    w.set('ble.enabled', False)
    real_server.pump(lambda: w.values.get('ble.status') == 'disabled', poll(bridge), w.receive)
    out = capsys.readouterr().out
    assert out.count('BLE: disabled, ble.enabled is off') == 2


def test_stored_settings_apply_without_starting_disabled_first(real_server, capsys):
    real_server.write_config({'ble.enabled': True, 'ble.name': 'Moana', 'ble.max_clients': 2})
    bridge = start_bridge(real_server)
    settle(real_server, bridge)
    assert bridge.status.value == 'enabled'
    assert (bridge.name.value, bridge.max_clients.value) == ('Moana', 2)
    assert 'BLE: disabled' not in capsys.readouterr().out


def test_unusable_trust_store_reports_error(real_server, capsys):
    with open(real_server.config_dir + 'ble_trust.json', 'w') as f:
        f.write('garbage')
    bridge = start_bridge(real_server)
    w = watcher(real_server, 'ble.status')
    real_server.pump(lambda: 'ble.status' in w.values, poll(bridge), w.receive)
    w.set('ble.enabled', True)
    real_server.pump(lambda: str(w.values.get('ble.status')).startswith('error: trust store'),
                     poll(bridge), w.receive)
    assert 'BLE: error: trust store' in capsys.readouterr().out
    with open(real_server.config_dir + 'ble_trust.json') as f:
        assert f.read() == 'garbage'  # never replaced: that would change the pilot identity
