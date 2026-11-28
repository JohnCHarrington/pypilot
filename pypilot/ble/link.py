"""The BLE link interface: the seam between the BLE transport and Bluetooth.

The transport sees Bluetooth only through these two shapes, the same on the
pilot and client sides:

  Link (pilot side, one per adapter)
      open(on_connect)     start accepting connections; on_connect(connection)
                           is called for each new one
      close()              stop accepting and close every connection
      is_open
      set_pilot_info(name, fingerprint_prefix, info)
                           what to advertise and serve (gatt.py): name
                           (ble.name) as the short local name, the 4-byte
                           fingerprint prefix as the scan response's service
                           data, info as the INFO characteristic's value. The
                           bridge calls it before open and whenever ble.name
                           changes, open or not
      set_advertising(on)  start or stop advertising; the bridge calls it as the
                           client count crosses ble.max_clients. Opening does
                           not advertise, closing stops it
      advertising          True while the pilot advertises
      poll()               deliver pending events; real links deliver from the
                           event loop and do nothing here

  Connection (one per BLE connection, either side)
      mtu                  the negotiated ATT MTU; a packet carries mtu - 3 bytes
      address              the peer's Bluetooth address
      send(packet) -> bool send one packet (<= mtu - 3 bytes). False means the
                           link is backed up: nothing was taken, try again later
      on_receive(data)     set by the user: called with each packet received
      on_close()           set by the user: called once when the peer closes
      close()              close it; the peer gets on_close after any packets
                           already sent
      closed
      poll()               deliver pending events (see Link.poll)

Packet boundaries carry no meaning: the record layer treats each direction
as one ordered byte stream.

Implementations: BlueZ (pilot), bleak (reference client) and the in-memory
pair here (tests), which has a configurable packet size and throughput limit
and a hook (Connection.wire) for tampering with packets in flight.
"""
import collections
import time

MIN_MTU = 23
MAX_MTU = 517
ATT_OVERHEAD = 3


def payload_size(mtu):
    '''the bytes one write or notification carries at this ATT MTU'''
    return mtu - ATT_OVERHEAD


class LinkClosed(Exception):
    '''connecting to a link that is not open'''


_CLOSE = object()


class MemoryConnection:
    '''one end of an in-memory BLE connection

    bytes_per_second limits what send() accepts (a token bucket with a burst
    of about 50 ms or one packet); None means unlimited. wire, if set, sees
    every packet this end sends and returns the packets to deliver instead
    (drop, change, duplicate or reorder them).
    '''

    def __init__(self, mtu, address, clock, bytes_per_second=None):
        if not MIN_MTU <= mtu <= MAX_MTU:
            raise ValueError(f'ATT MTU {mtu} outside {MIN_MTU}..{MAX_MTU}')
        self.mtu = mtu
        self.address = address
        self.clock = clock
        self.bytes_per_second = bytes_per_second
        self.peer = None
        self.inbox = collections.deque()
        self.closed = False
        self.on_receive = lambda data: None
        self.on_close = lambda: None
        self.wire = None
        self.sent_bytes = 0
        self.budget = 0
        self.budget_time = clock()

    def _take_budget(self, size):
        if self.bytes_per_second is None:
            return True
        now = self.clock()
        burst = max(payload_size(self.mtu), self.bytes_per_second * .05)
        self.budget = min(burst, self.budget + (now - self.budget_time) * self.bytes_per_second)
        self.budget_time = now
        if self.budget < size:
            return False
        self.budget -= size
        return True

    def send(self, packet):
        if len(packet) > payload_size(self.mtu):
            raise ValueError(f'packet of {len(packet)} bytes exceeds MTU {self.mtu} - 3')
        if self.closed:
            return False
        if not self._take_budget(len(packet)):
            return False
        self.sent_bytes += len(packet)
        packets = self.wire(bytes(packet)) if self.wire else [bytes(packet)]
        self.peer.inbox.extend(packets)
        return True

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.inbox.clear()
        self.peer.inbox.append(_CLOSE)

    def poll(self):
        while self.inbox and not self.closed:
            item = self.inbox.popleft()
            if item is _CLOSE:
                self.closed = True
                self.on_close()
                return
            self.on_receive(item)


class MemoryLink:
    '''the pilot side of the in-memory link; connect() makes the client side'''

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.is_open = False
        self.advertising = False
        self.advertising_calls = []  # every set_advertising(on), for tests
        self.name = self.fingerprint_prefix = self.info = None  # the last set_pilot_info
        self.on_connect = None
        self.connections = []  # pilot-side ends
        self.addresses = 0

    def open(self, on_connect):
        self.on_connect = on_connect
        self.is_open = True

    def close(self):
        self.is_open = False
        self.advertising = False
        for connection in self.connections:
            connection.close()
        self.connections = []

    def set_pilot_info(self, name, fingerprint_prefix, info):
        self.name, self.fingerprint_prefix, self.info = name, bytes(fingerprint_prefix), bytes(info)

    def set_advertising(self, advertising):
        self.advertising_calls.append(bool(advertising))
        self.advertising = bool(advertising and self.is_open)

    def connect(self, mtu=185, address=None, bytes_per_second=None):
        '''a client connects: returns its end; the pilot's on_connect sees the other

        bytes_per_second limits both directions.
        '''
        if not self.is_open:
            raise LinkClosed('the pilot is not accepting BLE connections')
        if address is None:
            self.addresses += 1
            address = f'02:00:00:00:00:{self.addresses & 0xff:02X}'
        client = MemoryConnection(mtu, 'pilot', self.clock, bytes_per_second)
        pilot = MemoryConnection(mtu, address, self.clock, bytes_per_second)
        client.peer, pilot.peer = pilot, client
        self.connections.append(pilot)
        self.on_connect(pilot)
        return client

    def poll(self):
        for connection in list(self.connections):
            connection.poll()
        self.connections = [c for c in self.connections if not c.closed]
