"""The cryptographic primitives of the BLE transport, all P-256 (spec #3).

Only P-256 ECDH and ECDSA, SHA-256, HMAC, HKDF and AES-GCM are used, so a
client can be written with WebCrypto, CryptoKit, Android or mbedTLS.

- Public keys travel as the 65-byte uncompressed SEC1 point.
- Signatures are raw 64-byte r || s (as WebCrypto produces), ECDSA with
  SHA-256. "A signature over X" signs the bytes X, so for a transcript hash
  the 32-byte digest is the signed message.
"""
import hashlib

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature, encode_dss_signature
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .trust_store import fingerprint, public_key_bytes  # noqa: F401  (re-exported)

PUBLIC_KEY_SIZE = 65
SIGNATURE_SIZE = 64
CLIENT_ID_SIZE = 16
KEY_SIZE = 32


def generate_key():
    return ec.generate_private_key(ec.SECP256R1())


def load_public_key(data):
    '''a P-256 public key from its 65-byte uncompressed encoding; ValueError if invalid'''
    data = bytes(data)
    if len(data) != PUBLIC_KEY_SIZE or data[0] != 4:
        raise ValueError('not an uncompressed P-256 point')
    return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), data)


def client_id(public_key):
    '''the first 16 bytes of the client key's fingerprint'''
    return fingerprint(public_key)[:CLIENT_ID_SIZE]


def sha256(*parts):
    h = hashlib.sha256()
    for part in parts:
        h.update(part)
    return h.digest()


def sign(private_key, message):
    '''raw r || s ECDSA-SHA-256 signature'''
    r, s = decode_dss_signature(private_key.sign(message, ec.ECDSA(hashes.SHA256())))
    return r.to_bytes(32, 'big') + s.to_bytes(32, 'big')


def verify(public_key, signature, message):
    '''True if signature (raw r || s) is valid for message'''
    if len(signature) != SIGNATURE_SIZE:
        return False
    der = encode_dss_signature(int.from_bytes(signature[:32], 'big'), int.from_bytes(signature[32:], 'big'))
    try:
        public_key.verify(der, message, ec.ECDSA(hashes.SHA256()))
    except InvalidSignature:
        return False
    return True


def ecdh(private_key, peer_public_key):
    return private_key.exchange(ec.ECDH(), peer_public_key)


def hkdf(shared, salt, info, length=KEY_SIZE):
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(shared)
