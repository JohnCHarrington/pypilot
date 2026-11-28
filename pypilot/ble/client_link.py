"""The client side of the BLE link interface, for the reference client tool.

  ClientLink
      scan(timeout) -> [Advertisement]   pilots advertising the pypilot service
      connect(address, mtu) -> Connection  (the link.Connection shape)
      wait(timeout)                      let events arrive for up to timeout s

Implementations: bleak (bleak_link.BleakLink, on a laptop) and the in-memory
one here, which reaches pilots on link.MemoryLink and, for tests, calls a
pump function from wait() so the pilot side runs in the same thread.
"""
import collections
import time

from .gatt import FINGERPRINT_PREFIX

# what a scan sees: the scan response's service data carries the first
# 4 bytes of the pilot identity fingerprint (None if it is missing)
Advertisement = collections.namedtuple('Advertisement', 'address name fingerprint_prefix')


class MemoryClientLink:
    def __init__(self, pump=None):
        self.pump = pump
        self.pilots = {}  # address -> (MemoryLink, name, fingerprint)

    def add_pilot(self, link, address, name, fingerprint):
        self.pilots[address] = (link, name, fingerprint)

    def scan(self, timeout=0):
        self.wait(0)
        return [Advertisement(address, name, fingerprint[:FINGERPRINT_PREFIX])
                for address, (link, name, fingerprint) in self.pilots.items() if link.advertising]

    def connect(self, address, mtu=185):
        if address not in self.pilots:
            raise ConnectionError(f'no pilot at {address}')
        link = self.pilots[address][0]
        try:
            return link.connect(mtu=mtu)
        except Exception as e:
            raise ConnectionError(str(e)) from e

    def wait(self, timeout):
        if self.pump:
            self.pump()
        time.sleep(min(timeout, .002))
