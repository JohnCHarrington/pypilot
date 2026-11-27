"""
Limits on trust requests: codes expire, one request at a time, a rate limit,
and "deny & ignore". Time is the injected clock: nothing here sleeps.
"""
import pytest

pytest.importorskip('cryptography')

from test_ble_connect import KEY, Pilot, new_key  # noqa: E402
from test_ble_trust import published_code, request_trust  # noqa: E402


@pytest.fixture
def pilot(real_server):
    return Pilot(real_server, trusted=[KEY])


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
    client.enter_code(f'{(int(published_code(pilot)) + 1) % 10 ** 6:06d}')
    pilot.pump(lambda: client.closed, client.poll)
    assert client.alert.name == 'trust-failed'


def expire(pilot, address=ADDRESS):
    client = request_trust(pilot, new_key(), address=address)
    assert not client.closed, client.alert
    pilot.clock.t += 120
    pilot.pump(lambda: client.closed, client.poll)
    assert client.alert.name == 'expired'


@pytest.mark.parametrize('end', [fail, expire])
def test_after_a_failed_or_expired_request_the_same_address_waits_10_s(pilot, end):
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


def test_deny_naming_another_address_leaves_the_pending_request_alone(pilot, tcp):
    client = request_trust(pilot, new_key(), address=ADDRESS)
    tcp.set('ble.trust.deny', '02:00:00:00:00:BB')  # an older request, already gone
    pilot.pump(lambda: True, client.poll, tcp.receive)
    client.enter_code(published_code(pilot))
    pilot.pump(lambda: client.established or client.closed, client.poll)
    assert client.established, client.alert
    assert refused(pilot, address='02:00:00:00:00:BB') == 'ignored'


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
