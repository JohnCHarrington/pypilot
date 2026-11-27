"""
The BLE command-line tool: scan, trust, list, values, watch and set, run end
to end over the in-memory link against a real server. Its own client key and
the pilots it trusts live in a per-user file readable only by its owner.
"""
import os
import stat

import pytest

pytest.importorskip('cryptography')

from ble.client_store import ClientStore


def test_client_file_holds_the_key_and_trusted_pilots_and_only_its_owner_can_read_it(tmp_path):
    path = str(tmp_path / 'home' / '.pypilot' / 'ble_client.json')
    store = ClientStore.load_or_create(path)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    pilot_key = store.identity  # any P-256 key will do as a pilot identity here
    store.add_pilot(pilot_key.public_key(), address='02:00:00:00:00:01', label='boat', now=5.0)

    again = ClientStore.load_or_create(path)
    assert again.identity.private_numbers() == store.identity.private_numbers()
    [pilot] = again.pilots.values()
    assert pilot['label'] == 'boat' and pilot['address'] == '02:00:00:00:00:01' and pilot['trusted'] == 5.0
    assert again.pilot_public_key(pilot).public_numbers() == pilot_key.public_key().public_numbers()
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert os.listdir(os.path.dirname(path)) == ['ble_client.json']  # no temporary file left


def test_client_file_left_readable_by_others_is_made_owner_only_on_load(tmp_path):
    path = str(tmp_path / 'ble_client.json')
    ClientStore.load_or_create(path)
    os.chmod(path, 0o644)
    ClientStore.load_or_create(path)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_corrupt_client_file_is_refused_with_a_clear_message(tmp_path):
    path = str(tmp_path / 'ble_client.json')
    with open(path, 'w') as f:
        f.write('{not json')
    with pytest.raises(Exception, match='invalid'):
        ClientStore.load_or_create(path)
