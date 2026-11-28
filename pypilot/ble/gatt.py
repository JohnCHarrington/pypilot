"""What the pilot advertises and serves over GATT (spec #3, "GATT and advertising").

Shared by the pilot's link (BlueZ) and the client links (bleak, Web
Bluetooth's page), so both sides use the same UUIDs and INFO layout.

  service  SERVICE_UUID, with three characteristics:
    RX     write and write-without-response, client to pilot
    TX     notify, pilot to client
    INFO   read, not secret: protocol version (1) | pilot identity
           fingerprint (32) | UTF-8 pilot name (ble.name)
  advertisement   the service UUID and a short local name (ble.name)
  scan response   service data for the service UUID: the first
                  FINGERPRINT_PREFIX bytes of the fingerprint
"""
from .handshake import PROTOCOL_VERSION

SERVICE_UUID = 'be508a6e-b8bc-404c-bb7a-413894ede7e2'
RX_UUID = 'be508a6e-0001-404c-bb7a-413894ede7e2'
TX_UUID = 'be508a6e-0002-404c-bb7a-413894ede7e2'
INFO_UUID = 'be508a6e-0003-404c-bb7a-413894ede7e2'

FINGERPRINT_PREFIX = 4
MAX_ATTRIBUTE = 512  # the longest value an ATT attribute can hold


def info_value(fingerprint, name):
    '''the INFO characteristic's bytes; a name too long for the attribute is cut at a character'''
    head = bytes([PROTOCOL_VERSION]) + fingerprint
    encoded = name.encode('utf-8')[:MAX_ATTRIBUTE - len(head)]
    return head + encoded.decode('utf-8', 'ignore').encode('utf-8')
