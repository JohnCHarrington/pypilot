"""The BLE trust store: the pilot identity's private key and the trusted clients.

One JSON file in the pypilot config directory, readable only by its owner
(mode 0600) and always replaced atomically, so it is never half-written.
Key material lives only here; it is never published as a pypilot value.
"""
import hashlib
import json
import os
import time

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

FILENAME = 'ble_trust.json'
VERSION = 1


class TrustStoreError(Exception):
    '''the trust store exists but cannot be used'''


def default_path():
    import server  # its configfilepath honours PYPILOT_CONFIG_DIR
    return server.configfilepath + FILENAME


def public_key_bytes(public_key):
    '''the 65-byte uncompressed SEC1 encoding of a P-256 public key'''
    return public_key.public_bytes(serialization.Encoding.X962,
                                   serialization.PublicFormat.UncompressedPoint)


def fingerprint(public_key):
    '''SHA-256 of the uncompressed public key'''
    return hashlib.sha256(public_key_bytes(public_key)).digest()


class TrustStore:
    def __init__(self, path, identity, clients=None):
        self.path = path
        self.identity = identity  # the pilot identity's private key
        self.clients = clients if clients is not None else {}

    @classmethod
    def load_or_create(cls, path=None):
        '''load the store, or create it with a new pilot identity on first start'''
        path = path or default_path()
        try:
            with open(path, 'rb') as f:
                data = f.read()
        except FileNotFoundError:
            store = cls(path, ec.generate_private_key(ec.SECP256R1()))
            store.save()
            return store
        except OSError as e:
            raise TrustStoreError(f'cannot read {path}: {e}') from e

        try:
            doc = json.loads(data)
            if doc.get('version') != VERSION:
                raise ValueError('unsupported version {!r}'.format(doc.get('version')))
            identity = serialization.load_pem_private_key(doc['identity'].encode(), password=None)
            if not isinstance(identity, ec.EllipticCurvePrivateKey) or \
               not isinstance(identity.curve, ec.SECP256R1):
                raise ValueError('identity is not a P-256 key')
            clients = doc.get('clients', {})
        except Exception as e:
            raise TrustStoreError(f'invalid {path}: {e}') from e
        return cls(path, identity, clients)

    def fingerprint(self):
        '''the pilot identity fingerprint as hex'''
        return fingerprint(self.identity.public_key()).hex()

    def add_client(self, public_key, name='', address='', now=None):
        '''store a trusted client and save; returns its client id as hex'''
        client_id = fingerprint(public_key)[:16].hex()
        self.clients[client_id] = {
            'public_key': public_key_bytes(public_key).hex(),
            'name': name,
            'address': address,
            'trusted': time.time() if now is None else now,
            'last_connected': None,
        }
        self.save()
        return client_id

    def client_public_key(self, client_id):
        '''the public key of a trusted client (client id as bytes), or None'''
        client = self.clients.get(bytes(client_id).hex())
        if not client:
            return None
        return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(),
                                                            bytes.fromhex(client['public_key']))

    def save(self):
        '''atomically replace the file: write a 0600 temporary file, fsync, rename'''
        identity = self.identity.private_bytes(serialization.Encoding.PEM,
                                               serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()).decode()
        data = json.dumps({'version': VERSION, 'identity': identity, 'clients': self.clients},
                          indent=1, sort_keys=True).encode()
        directory = os.path.dirname(os.path.abspath(self.path))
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
