"""
Limits on trust requests: codes expire, one request at a time, a rate limit,
and "deny & ignore". Time is the injected clock: nothing here sleeps.
"""
import pytest

pytest.importorskip('cryptography')

from ble_helpers import RawConnection, new_key, published_code, request_trust, wrong  # noqa: E402

from ble import record, trust  # noqa: E402


@pytest.fixture
def tcp(real_server):
    tcp = real_server.raw_client()
    tcp.watch('ble.trust.request', 'ble.trust.code')
    return tcp


def test_a_trust_code_expires_after_120_s_and_the_request_values_clear(pilot, tcp):
    client = request_trust(pilot, new_key())
    code = published_code(pilot)
    pilot.pump(lambda: tcp.values.get('ble.trust.code') == code, tcp.receive)

    pilot.clock.t += 119
    pilot.pump(lambda: True, client.poll)
    assert not client.closed

    pilot.clock.t += 1
    pilot.pump(lambda: client.closed and tcp.values['ble.trust.code'] == ''
               and tcp.values['ble.trust.request'] == '', client.poll, tcp.receive)
    assert client.alert.name == 'expired'


def test_a_request_not_finished_when_the_code_expires_gets_expired_even_mid_exchange(pilot, tcp):
    sent = []

    def stall_after_first_commit(packet):  # the client's link dies once the rounds start
        sent.append(packet)
        return [packet] if len(sent) == 1 else []

    client = request_trust(pilot, new_key())
    pilot.clock.t += 100
    client.channel.connection.wire = stall_after_first_commit
    client.enter_code(published_code(pilot))
    pilot.pump(lambda: sent, client.poll)

    pilot.clock.t += 19.9
    pilot.pump(lambda: True, client.poll)
    assert not client.closed

    pilot.clock.t += .1  # 120 s after the request started
    pilot.pump(lambda: client.closed and tcp.values.get('ble.trust.code') == ''
               and tcp.values.get('ble.trust.request') == '', client.poll, tcp.receive)
    assert client.alert.name == 'expired'


def test_a_second_trust_request_while_one_is_pending_gets_busy(pilot):
    first = request_trust(pilot, new_key())
    code = published_code(pilot)
    second = request_trust(pilot, new_key())
    pilot.pump(lambda: second.closed, second.poll)
    assert second.alert.name == 'busy'
    assert second.trust_pending is None

    # the pending request is unaffected
    assert published_code(pilot) == code
    first.enter_code(code)
    pilot.pump(lambda: first.established or first.closed, first.poll)
    assert first.established, first.alert


ADDRESS = '02:00:00:00:00:AA'


def refused(pilot, address=ADDRESS):
    '''the alert name a new trust request from this address gets, or None if it is pending'''
    client = request_trust(pilot, new_key(), address=address)
    if client.closed:
        return client.alert.name
    client.close()
    pilot.pump(lambda: pilot.bridge.trust.pending is None)
    return None


def fail(pilot, address=ADDRESS):
    client = request_trust(pilot, new_key(), address=address)
    assert not client.closed, client.alert
    client.enter_code(wrong(published_code(pilot)))
    pilot.pump(lambda: client.closed, client.poll)
    assert client.alert.name == 'trust-failed'


def expire(pilot, address=ADDRESS):
    client = request_trust(pilot, new_key(), address=address)
    assert not client.closed, client.alert
    pilot.clock.t += 120
    pilot.pump(lambda: client.closed, client.poll)
    assert client.alert.name == 'expired'


def hang_up(pilot, address=ADDRESS):
    client = request_trust(pilot, new_key(), address=address)
    assert not client.closed, client.alert
    client.close()  # the client goes away mid-request
    pilot.pump(lambda: pilot.bridge.trust.pending is None)


def break_protocol(pilot, address=ADDRESS):
    raw = RawConnection(pilot, address=address)
    hello = trust.ClientTrust(new_key(), 'phone').start()[0]
    raw.send(record.encode(hello.record_type, hello.body))
    pilot.pump(lambda: raw.records(), raw.connection.poll)
    raw.send(record.encode(record.HANDSHAKE, bytes([0x12, 5]) + bytes(16)))  # round 5, not 0
    pilot.pump(lambda: raw.connection.closed, raw.connection.poll)
    kind, body = raw.records()[-1]
    assert record.Alert.from_body(body).name == 'protocol'


@pytest.mark.parametrize('end', [fail, expire, hang_up, break_protocol])
def test_after_a_request_that_ends_untrusted_the_same_address_waits_10_s(pilot, end):
    end(pilot)
    assert refused(pilot) == 'rate-limited'
    assert refused(pilot, address='02:00:00:00:00:BB') is None  # other addresses are not held up
    pilot.clock.t += 9.9
    assert refused(pilot) == 'rate-limited'
    pilot.clock.t += .1
    assert refused(pilot) is None


def address(i):
    return f'02:00:00:00:01:{i:02X}'


def test_at_most_6_trust_requests_a_minute_are_allowed_overall(pilot):
    for i in range(6):
        assert refused(pilot, address(i)) is None
        pilot.clock.t += 5
    assert refused(pilot, address(6)) == 'rate-limited'
    pilot.clock.t += 30  # the first request was 60 s ago
    assert refused(pilot, address(7)) is None
    assert refused(pilot, address(8)) == 'rate-limited'


def deny_and_check_ignored(pilot, tcp, deny_value):
    client = request_trust(pilot, new_key(), address=ADDRESS)
    tcp.set('ble.trust.deny', deny_value)
    pilot.pump(lambda: client.closed and tcp.values.get('ble.trust.code') == ''
               and tcp.values.get('ble.trust.request') == '', client.poll, tcp.receive)
    assert client.alert.name == 'ignored'

    assert refused(pilot) == 'ignored'
    assert refused(pilot, address='02:00:00:00:00:BB') is None
    pilot.clock.t += 3599
    assert refused(pilot) == 'ignored'
    pilot.clock.t += 1
    assert refused(pilot) is None


def test_deny_ends_the_pending_request_and_ignores_that_address_for_an_hour(pilot, tcp):
    deny_and_check_ignored(pilot, tcp, True)


def test_deny_may_name_the_pending_request_by_address(pilot, tcp):
    deny_and_check_ignored(pilot, tcp, ADDRESS)


def test_deny_naming_another_address_does_nothing(pilot, tcp):
    client = request_trust(pilot, new_key(), address=ADDRESS)
    tcp.set('ble.trust.deny', '02:00:00:00:00:BB')  # an older request, already gone
    pilot.pump(lambda: True, client.poll, tcp.receive)
    client.enter_code(published_code(pilot))
    pilot.pump(lambda: client.established or client.closed, client.poll)
    assert client.established, client.alert
    assert refused(pilot, address='02:00:00:00:00:BB') is None  # not ignored


def test_deny_with_nothing_pending_ignores_no_one(pilot, tcp):
    tcp.set('ble.trust.deny', ADDRESS)
    tcp.set('ble.trust.deny', True)
    pilot.pump(lambda: True, tcp.receive)
    assert refused(pilot) is None


def test_the_ignore_list_is_checked_before_the_rate_limit_and_busy(pilot, tcp):
    request_trust(pilot, new_key(), address=ADDRESS)
    tcp.set('ble.trust.deny', ADDRESS)
    pilot.pump(lambda: pilot.bridge.trust.pending is None, tcp.receive)
    for i in range(5):  # the denied request was the first of 6 this minute
        assert refused(pilot, address(i)) is None
    assert refused(pilot, address(6)) == 'rate-limited'
    assert refused(pilot) == 'ignored'
    pilot.clock.t += 60
    pending = request_trust(pilot, new_key(), address=address(7))
    assert not pending.closed
    assert refused(pilot, address(8)) == 'busy'
    assert refused(pilot) == 'ignored'
