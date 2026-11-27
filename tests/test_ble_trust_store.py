"""
The BLE trust store: the pilot identity and trusted clients, kept in one
owner-only file in the pypilot config directory and written atomically.
"""
import hashlib
import os
import stat

import pytest

pytest.importorskip('cryptography')

from cryptography.hazmat.primitives.asymmetric import ec

from ble import trust_store
from ble.trust_store import TrustStore, TrustStoreError

# the P-256 generator point (SEC 2, section 2.4.2): the public key of private key 1
P256_GX = bytes.fromhex('6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296')
P256_GY = bytes.fromhex('4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5')


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def test_first_start_creates_owner_only_file(tmp_path):
    path = tmp_path / 'ble_trust.json'
    old = os.umask(0o022)  # a usual umask, which would leave a plain file world-readable
    try:
        TrustStore.load_or_create(str(path))
    finally:
        os.umask(old)
    assert mode(path) == 0o600


def test_identity_survives_restart(tmp_path):
    path = str(tmp_path / 'ble_trust.json')
    first = TrustStore.load_or_create(path)
    second = TrustStore.load_or_create(path)
    assert second.fingerprint() == first.fingerprint()
    assert len(first.fingerprint()) == 64


def test_fingerprint_is_sha256_of_uncompressed_public_key(tmp_path):
    store = TrustStore(str(tmp_path / 'ble_trust.json'), ec.derive_private_key(1, ec.SECP256R1()))
    assert store.fingerprint() == hashlib.sha256(b'\x04' + P256_GX + P256_GY).hexdigest()


def test_distinct_pilots_get_distinct_identities(tmp_path):
    a = TrustStore.load_or_create(str(tmp_path / 'a.json'))
    b = TrustStore.load_or_create(str(tmp_path / 'b.json'))
    assert a.fingerprint() != b.fingerprint()


def test_save_tightens_permissions_of_existing_file(tmp_path):
    path = str(tmp_path / 'ble_trust.json')
    store = TrustStore.load_or_create(path)
    os.chmod(path, 0o644)
    store.save()
    assert mode(path) == 0o600
    assert TrustStore.load_or_create(path).fingerprint() == store.fingerprint()


def test_failed_write_leaves_previous_file_intact(tmp_path, monkeypatch):
    path = str(tmp_path / 'ble_trust.json')
    store = TrustStore.load_or_create(path)
    with open(path, 'rb') as f:
        before = f.read()

    real_write = os.write

    def write_half_then_fail(fd, data):
        real_write(fd, data[:len(data) // 2])
        raise OSError('disk full')

    monkeypatch.setattr(trust_store.os, 'write', write_half_then_fail)
    with pytest.raises(OSError):
        store.save()
    monkeypatch.undo()

    with open(path, 'rb') as f:
        assert f.read() == before
    assert os.listdir(tmp_path) == ['ble_trust.json']  # no temporary file left behind


def test_crash_before_replace_leaves_previous_file_intact(tmp_path, monkeypatch):
    path = str(tmp_path / 'ble_trust.json')
    store = TrustStore.load_or_create(path)
    fingerprint = store.fingerprint()

    def fail(*args):
        raise OSError('power cut')

    monkeypatch.setattr(trust_store.os, 'replace', fail)
    with pytest.raises(OSError):
        store.save()
    monkeypatch.undo()

    assert TrustStore.load_or_create(path).fingerprint() == fingerprint
    assert os.listdir(tmp_path) == ['ble_trust.json']


def test_unreadable_store_is_an_error_not_a_new_identity(tmp_path):
    '''a new identity would silently lock out every trusted client'''
    path = tmp_path / 'ble_trust.json'
    path.write_text('{"version": 1, "identity": "not a key"')
    with pytest.raises(TrustStoreError):
        TrustStore.load_or_create(str(path))
    assert path.read_text() == '{"version": 1, "identity": "not a key"'


def test_default_path_is_in_pypilot_config_dir(monkeypatch, tmp_path):
    import server
    monkeypatch.setattr(server, 'configfilepath', str(tmp_path) + '/')
    assert trust_store.default_path() == str(tmp_path) + '/ble_trust.json'
