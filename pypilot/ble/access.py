"""Who has access: the trusted-client list, the connected sessions and revoke trust.

Owns three ble.* values, all JSON so any client name or address is safe on
the wire:

  ble.trust.clients  (read-only) each trusted client's id, name, address,
                     when trusted and when it last connected
  ble.sessions       (read-only) each connected client's id and name
  ble.trust.revoke   (writable) set it to a client id to revoke trust: the
                     client leaves the trust store and its sessions close
                     at once with the revoked alert

Any pypilot client (trusted BLE client, web UI, LAN TCP client) can read and
write these; the LAN is the perimeter.  Times are wall-clock seconds.

update(sessions) runs on every bridge poll: it records "last connected" for
sessions that have just been established and republishes the two lists when
they change (the trust store may also change elsewhere, e.g. a trust request
being approved).
"""
import logging
import time

from values import JSONValue

from .record import REVOKED

log = logging.getLogger('ble')


class RevokeProperty(JSONValue):
    '''ble.trust.revoke: writable; every set (even a repeated id) revokes'''

    def __init__(self, on_revoke):
        self.on_revoke = None  # Value.__init__ sets the initial value first
        super().__init__('ble.trust.revoke', '')
        self.info['writable'] = True
        self.on_revoke = on_revoke

    def set(self, value):
        super().set(value)
        if self.on_revoke and value:
            self.on_revoke(value)


class Access:
    def __init__(self, register, trust_store, wall_clock=time.time):
        self.trust_store = trust_store
        self.wall_clock = wall_clock
        self.sessions = []  # the bridge's current sessions, from the last update
        self.recorded = set()  # sessions whose connection is already recorded
        self.clients = register(JSONValue('ble.trust.clients', []))
        self.session_list = register(JSONValue('ble.sessions', []))
        self.revoke_value = register(RevokeProperty(self.revoke))

    def client_list(self):
        if not self.trust_store:
            return []
        clients = self.trust_store.clients
        return [{'id': client_id, 'name': c.get('name', ''), 'address': c.get('address', ''),
                 'trusted': c.get('trusted'), 'last_connected': c.get('last_connected')}
                for client_id, c in sorted(clients.items(), key=lambda i: (i[1].get('trusted') or 0, i[0]))]

    def connected(self):
        '''the established sessions with their client ids as hex'''
        return [(s, bytes(s.client_id).hex()) for s in self.sessions
                if s.established and not s.closed]

    def update(self, sessions):
        self.sessions = list(sessions)
        self.recorded &= set(self.sessions)
        newly = [(s, i) for s, i in self.connected() if s not in self.recorded]
        if newly and self.trust_store:
            now = self.wall_clock()
            for session, client_id in newly:
                self.recorded.add(session)
                client = self.trust_store.clients.get(client_id)
                if client:
                    client['last_connected'] = now
            self.trust_store.save()
        self.publish()

    def publish(self):
        clients = self.trust_store.clients if self.trust_store else {}
        self.clients.update(self.client_list())
        self.session_list.update([{'id': client_id, 'name': clients.get(client_id, {}).get('name', '')}
                                  for _s, client_id in self.connected()])

    def revoke(self, client_id):
        '''revoke trust from one client; the others are unaffected'''
        if not isinstance(client_id, str) or not self.trust_store:
            return
        client_id = client_id.lower()
        if self.trust_store.clients.pop(client_id, None) is not None:
            self.trust_store.save()
            log.info('BLE: revoked trust from client %s', client_id)
        for session, session_client in self.connected():
            if session_client == client_id:
                session.abort(REVOKED, 'trust revoked')
        self.publish()
