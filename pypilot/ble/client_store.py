"""The reference client's own file: its client key and the pilots it trusts.

One JSON file per user (by default ~/.pypilot/ble_client.json), readable
only by its owner (mode 0600) and always replaced atomically, the same way
as the pilot's trust store.

  identity   this client's P-256 private key (PEM)
  name       the client name sent with a trust request
  pilots     {pilot identity fingerprint hex: {public_key hex, address,
              label, trusted}}
"""
import json
import os
import socket
import stat
import time

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from .trust_store import fingerprint, public_key_bytes

VERSION = 1


class ClientStoreError(Exception):
    '''the client file exists but cannot be used'''


def default_path():
    return os.path.join(os.path.expanduser('~'), '.pypilot', 'ble_client.json')


class ClientStore:
    def __init__(self, path, identity, name, pilots=None):
        self.path = path
        self.identity = identity  # this client's private key
        self.name = name
        self.pilots = pilots if pilots is not None else {}

    @classmethod
    def load_or_create(cls, path=None):
        '''load the file, or create it with a new client key on first use'''
        path = path or default_path()
        try:
            with open(path, 'rb') as f:
                data = f.read()
                mode = stat.S_IMODE(os.fstat(f.fileno()).st_mode)
        except FileNotFoundError:
            store = cls(path, ec.generate_private_key(ec.SECP256R1()), socket.gethostname())
            store.save()
            return store
        except OSError as e:
            raise ClientStoreError(f'cannot read {path}: {e}') from e
        if mode & 0o077:
            os.chmod(path, 0o600)  # it holds the client key
        try:
            doc = json.loads(data)
            if doc.get('version') != VERSION:
                raise ValueError('unsupported version {!r}'.format(doc.get('version')))
            identity = serialization.load_pem_private_key(doc['identity'].encode(), password=None)
            if not isinstance(identity, ec.EllipticCurvePrivateKey) or \
               not isinstance(identity.curve, ec.SECP256R1):
                raise ValueError('identity is not a P-256 key')
            return cls(path, identity, str(doc.get('name', '')), dict(doc.get('pilots', {})))
        except Exception as e:
            raise ClientStoreError(f'invalid {path}: {e}') from e

    def add_pilot(self, public_key, address, label='', now=None):
        '''trust a pilot identity and save; returns its fingerprint as hex'''
        fpr = fingerprint(public_key).hex()
        self.pilots[fpr] = {
            'public_key': public_key_bytes(public_key).hex(),
            'address': address,
            'label': label,
            'trusted': time.time() if now is None else now,
        }
        self.save()
        return fpr

    @staticmethod
    def pilot_public_key(pilot):
        '''the pilot identity public key of a pilots entry'''
        return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(),
                                                            bytes.fromhex(pilot['public_key']))

    def save(self):
        '''atomically replace the file: write a 0600 temporary file, fsync, rename'''
        identity = self.identity.private_bytes(serialization.Encoding.PEM,
                                               serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()).decode()
        data = json.dumps({'version': VERSION, 'identity': identity, 'name': self.name,
                           'pilots': self.pilots}, indent=1, sort_keys=True).encode()
        directory = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(directory, mode=0o700, exist_ok=True)
        tmp = self.path + '.tmp'
        try:
            os.unlink(tmp)  # left by a crash during an earlier save
        except FileNotFoundError:
            pass
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(fd, view):]
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        dirfd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
