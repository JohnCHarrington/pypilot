"""
The trust request: a new client asks to be trusted, the pilot publishes a
trust code, the user types it into the client, and the 20-round commit/reveal
exchange proves both sides know it before they swap identity keys.
"""
import time

import pytest

pytest.importorskip('cryptography')

from ble import trust

OWN = b'\x04' + bytes([1]) * 64
PEER = b'\x04' + bytes([2]) * 64
NONCE = bytes(range(16))


# -- the published contract -------------------------------------------------

def test_commitment_is_truncated_hmac_of_both_ephemerals_and_the_code_bit():
    # HMAC-SHA-256(key = nonce, own eph | peer eph | (0x80 | r)), cut to 16 bytes
    assert trust.commitment(NONCE, OWN, PEER, 0).hex() == '8639d68d5a70f3b585f4d04f9e0271aa'
    assert trust.commitment(NONCE, OWN, PEER, 1).hex() == '057cad675245f7ab7dbe3e4242d1ee1c'


def test_code_bits_are_the_20_bits_of_the_code_lowest_first():
    bits = trust.code_bits('123456')  # 0x1e240
    assert len(bits) == 20
    assert bits[:8] == [0, 0, 0, 0, 0, 0, 1, 0]
    assert bits[16:] == [1, 0, 0, 0]
    assert trust.code_bits('000000') == [0] * 20
    assert trust.code_bits('999999')[:4] == [1, 1, 1, 1]  # 0xf423f


# -- over the in-memory link, through the bridge, to a real server ------------

from test_ble_connect import KEY, Lines, Pilot, new_key  # noqa: E402

from ble.reference_client import BLEClient  # noqa: E402
from ble.trust_store import TrustStore  # noqa: E402


@pytest.fixture
def pilot(real_server):
    return Pilot(real_server, trusted=[KEY])


def request_trust(pilot, key, name='new phone', **kwargs):
    '''a reference client making a trust request; returns once the pilot replied'''
    connection = pilot.link.connect(mtu=kwargs.pop('mtu', 185), **kwargs)
    client = BLEClient.request_trust(connection, key, name)
    pilot.pump(lambda: client.trust_pending or client.closed, client.poll)
    return client


def published_code(pilot):
    return pilot.bridge.trust.code.value


def test_correct_code_makes_the_client_trusted_and_the_session_carries_on(pilot, real_server):
    key = new_key()
    client = request_trust(pilot, key)
    assert client.trust_pending == 120  # seconds until the code expires
    client.enter_code(published_code(pilot))
    pilot.pump(lambda: client.established or client.closed, client.poll)
    assert client.established, client.alert
    assert client.pilot_identity.public_numbers() == pilot.identity.public_numbers()

    store = TrustStore.load_or_create(pilot.store_path)
    [entry] = [c for c in store.clients.values() if c['name'] == 'new phone']
    assert entry['address'] == pilot.link.connections[-1].address

    lines = Lines(client)
    client.write('watch={"ap.enabled": true}\n')
    client.flush()
    pilot.pump(lambda: 'ap.enabled=false\n' in lines.lines, lines)

    client.close()
    pilot.pump(lambda: not pilot.link.connections)
    again = BLEClient(pilot.link.connect(), key, client.pilot_identity)
    pilot.pump(lambda: again.established or again.closed, again.poll)
    assert again.established, again.alert


def test_request_and_code_are_shown_to_tcp_and_trusted_ble_watchers_until_it_ends(pilot, real_server):
    tcp = real_server.raw_client()
    tcp.watch('ble.trust.request', 'ble.trust.code')
    watcher = BLEClient(pilot.link.connect(), KEY, pilot.identity)
    pilot.pump(lambda: watcher.established, watcher.poll)
    lines = Lines(watcher)
    watcher.write('watch={"ble.trust.request": true, "ble.trust.code": true}\n')
    watcher.flush()
    pilot.pump(lambda: 'ble.trust.code=""\n' in lines.lines and tcp.values.get('ble.trust.code') == '',
               lines, tcp.receive)

    name = 'Ann\'s "phone"\nap.enabled=true'  # untrusted text must stay one JSON value
    client = request_trust(pilot, new_key(), name=name)
    code = published_code(pilot)
    assert len(code) == 6 and code.isdigit()
    pilot.pump(lambda: tcp.values['ble.trust.code'] == code and f'ble.trust.code="{code}"\n' in lines.lines,
               tcp.receive, lines)
    request = tcp.values['ble.trust.request']
    assert request['name'] == name
    assert request['address'] == pilot.link.connections[-1].address
    assert 100 < request['expires'] - time.time() <= 120
    assert not tcp.errors

    client.enter_code(code)
    seen = len(lines.lines)
    pilot.pump(lambda: client.established and tcp.values['ble.trust.code'] == ''
               and tcp.values['ble.trust.request'] == ''
               and {'ble.trust.code=""\n', 'ble.trust.request=""\n'} <= set(lines.lines[seen:]),
               client.poll, tcp.receive, lines)


def wrong(code):
    return f'{(int(code) + 1) % 10 ** 6:06d}'


def test_wrong_code_fails_ends_the_request_and_uses_up_the_code(pilot, real_server):
    tcp = real_server.raw_client()
    tcp.watch('ble.trust.code')
    pilot.bridge.trust.random_code = iter(['123456', '654321']).__next__
    key = new_key()
    client = request_trust(pilot, key)
    pilot.pump(lambda: tcp.values.get('ble.trust.code') == '123456', tcp.receive)
    client.enter_code(wrong('123456'))
    pilot.pump(lambda: client.closed and tcp.values['ble.trust.code'] == '', client.poll, tcp.receive)
    assert client.alert.name == 'trust-failed'
    assert not client.established
    assert pilot.bridge.trust.pending is None

    # the old code is no good for the next request, which has a new one
    second = request_trust(pilot, key)
    assert published_code(pilot) == '654321'
    second.enter_code('123456')
    pilot.pump(lambda: second.closed, second.poll)
    assert second.alert.name == 'trust-failed'
    store = TrustStore.load_or_create(pilot.store_path)
    assert [c['name'] for c in store.clients.values()] == ['phone']  # only the client trusted before


def test_waiting_for_the_user_to_type_the_code_is_not_a_handshake_timeout(pilot):
    client = request_trust(pilot, new_key())
    pilot.clock.t += 60  # the user takes a minute
    pilot.pump(lambda: True, client.poll)
    client.enter_code(published_code(pilot))
    pilot.pump(lambda: client.established or client.closed, client.poll)
    assert client.established, client.alert


# -- a man in the middle, on the pure state machines --------------------------

from ble import crypto, handshake, record  # noqa: E402


class Request:
    '''what the trust manager hands the pilot's exchange'''

    def __init__(self, code):
        self.code, self.expiry = code, 120
        self.ended = False

    def code_entered(self):
        pass

    def failed(self):
        self.ended = True

    def trusted(self, public_key):
        raise AssertionError('the man in the middle must not become trusted')


def pilot_taking_trust_requests(code):
    pilot = handshake.PilotHandshake(new_key(), lambda client_id: None)
    request = Request(code)
    pilot.hello_handlers[handshake.TRUST_HELLO] = trust.PilotTrust(pilot, lambda name: request).hello
    return pilot, request


def bodies(events):
    return [e.body for e in events if isinstance(e, handshake.Send)]


def receive(machine, body):
    return bodies(machine.receive(record.HANDSHAKE, body))


def ephemeral():
    return crypto.public_key_bytes(new_key().public_key())


def test_relay_that_swaps_in_its_own_ephemeral_keys_fails_the_first_commitment_check():
    code = '123456'
    pilot, request = pilot_taking_trust_requests(code)
    victim = trust.ClientTrust(new_key(), 'phone')
    mitm = ephemeral()  # replaces eC towards the pilot and eP towards the client

    [hello] = bodies(victim.start())
    [pending] = receive(pilot, trust.hello_message(mitm, b'phone'))
    receive(victim, bytes([handshake.TRUST_PENDING]) + mitm + pending[1 + 65:])

    [commit] = bodies(victim.enter_code(code))  # the user typed the right code
    [pilot_commit] = receive(pilot, commit)  # commitments relayed unchanged
    [reveal] = receive(victim, pilot_commit)
    with pytest.raises(record.Alert) as failure:
        receive(pilot, reveal)
    assert failure.value.name == 'trust-failed'
    assert request.ended  # the code is used up


def test_attacker_learning_each_bit_from_the_client_fails_at_its_first_wrong_guess():
    # The attacker runs its own exchange with each side. Each round it commits
    # to the client with a guessed bit, learns the real bit from the client's
    # reveal, and uses that with the pilot. A wrong guess is caught by the client.
    code = '123456'  # bits 0-5 are 0, bit 6 is 1
    pilot, request = pilot_taking_trust_requests(code)
    victim = trust.ClientTrust(new_key(), 'phone')
    eA1, eA2 = ephemeral(), ephemeral()  # the attacker's keys towards the client and the pilot

    [hello] = bodies(victim.start())
    eC, _name = trust.parse_hello(hello)
    [pending] = receive(pilot, trust.hello_message(eA2, b'phone'))
    eP = pending[1:1 + 65]
    receive(victim, trust.message(handshake.TRUST_PENDING, eA1, (120).to_bytes(2, 'big')))
    [victim_commit] = bodies(victim.enter_code(code))

    learned = []
    with pytest.raises(record.Alert) as failure:
        for i in range(trust.ROUNDS):
            guess, nonce1 = 0, bytes([i]) * 16
            cc = victim_commit[2:]
            [victim_reveal] = receive(victim, trust.message(
                handshake.TRUST_COMMIT, bytes([i]), trust.commitment(nonce1, eA1, eC, guess)))
            nc = victim_reveal[2:]
            bit = [b for b in (0, 1) if trust.commitment(nc, eC, eA1, b) == cc][0]
            learned.append(bit)

            nonce2 = bytes([0x80 | i]) * 16  # the pilot is given the right bit
            receive(pilot, trust.message(handshake.TRUST_COMMIT, bytes([i]), trust.commitment(nonce2, eA2, eP, bit)))
            receive(pilot, trust.message(handshake.TRUST_REVEAL, bytes([i]), nonce2))

            out = receive(victim, trust.message(handshake.TRUST_REVEAL, bytes([i]), nonce1))
            victim_commit = out[0] if out else None
    assert failure.value.name == 'trust-failed'
    assert learned == trust.code_bits(code)[:7]  # caught in round 6, the first wrong guess
    assert victim.pilot_identity is None
    assert not request.ended  # the pilot was fooled so far; the client stopped the attack


def test_commitments_on_the_wire_follow_the_contract_for_both_sides():
    code = '987654'
    pilot, _request = pilot_taking_trust_requests(code)
    client = trust.ClientTrust(new_key(), 'phone')
    [hello] = bodies(client.start())
    [pending] = receive(pilot, hello)
    eC, eP = hello[2:2 + 65], pending[1:1 + 65]
    receive(client, pending)
    [commit] = bodies(client.enter_code(code))
    bits = trust.code_bits(code)
    for i in range(trust.ROUNDS):
        [pilot_commit] = receive(pilot, commit)
        [reveal] = receive(client, pilot_commit)
        [pilot_reveal] = receive(pilot, reveal)[:1]
        assert commit[:2] == bytes([handshake.TRUST_COMMIT, i]) and reveal[:2] == bytes([handshake.TRUST_REVEAL, i])
        assert commit[2:] == trust.commitment(reveal[2:], eC, eP, bits[i])  # own eph first
        assert pilot_commit[2:] == trust.commitment(pilot_reveal[2:], eP, eC, bits[i])
        assert pilot_commit[2:] != trust.commitment(pilot_reveal[2:], eP, eC, 1 - bits[i])
        events = client.receive(record.HANDSHAKE, pilot_reveal)
        commit = bodies(events)[0] if i < trust.ROUNDS - 1 else None
    [keys] = events
    assert isinstance(keys, handshake.Keys)
