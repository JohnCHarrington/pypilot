"""
The outgoing scheduler: latest value wins for pilot -> client lines.

These tests use the session's outgoing-queue contract (push, pop, len), the
seam the session takes lines through. The end-to-end behaviour at 5 KB/s is
in test_ble_bandwidth.py.
"""
import pytest

pytest.importorskip('cryptography')

from ble import record
from ble.scheduler import LatestValueQueue


def drain(queue):
    lines = []
    while True:
        line = queue.pop()
        if line is None:
            return lines
        lines.append(line)


def test_a_newer_line_for_a_pending_name_replaces_the_older_in_place():
    queue = LatestValueQueue()
    queue.push(b'ap.heading=10\n')
    queue.push(b'ap.mode="compass"\n')
    queue.push(b'ap.heading=11\n')
    assert len(queue) == 2
    assert drain(queue) == [b'ap.heading=11\n', b'ap.mode="compass"\n']


def test_ordered_lines_go_in_order_and_before_conflatable_ones():
    queue = LatestValueQueue()
    queue.push(b'ap.heading=10\n')
    queue.push(b'values={"ap.heading": {"type": "SensorValue"}}\n')
    queue.push(b'error=invalid unknown value: foo\n')
    queue.push(b'values={"ap.mode": {"type": "EnumProperty"}}\n')
    queue.push(b'not a value line\n')
    queue.push(b'ap.mode="gps"\n')
    assert drain(queue) == [
        b'values={"ap.heading": {"type": "SensorValue"}}\n',
        b'error=invalid unknown value: foo\n',
        b'values={"ap.mode": {"type": "EnumProperty"}}\n',
        b'not a value line\n',
        b'ap.heading=10\n',
        b'ap.mode="gps"\n',
    ]


def test_the_name_longest_without_being_sent_goes_next():
    queue = LatestValueQueue()
    for name in (b'big', b'small', b'other'):
        queue.push(name + b'=1\n')
    assert drain(queue) == [b'big=1\n', b'small=1\n', b'other=1\n']
    queue.push(b'other=2\n')
    queue.push(b'small=2\n')
    queue.push(b'big=2\n')
    assert drain(queue) == [b'big=2\n', b'small=2\n', b'other=2\n']


def test_a_name_never_sent_goes_before_one_already_sent():
    queue = LatestValueQueue()
    queue.push(b'big=1\n')
    queue.pop()
    queue.push(b'big=2\n')
    queue.push(b'new=1\n')
    assert drain(queue) == [b'new=1\n', b'big=2\n']


def test_going_over_the_ordered_cap_is_an_overload():
    queue = LatestValueQueue()
    line = b'values={' + b' ' * 1014 + b'}\n'  # 1 KB
    for _ in range(64):
        queue.push(line)  # exactly 64 KB is allowed
    with pytest.raises(record.Alert) as raised:
        queue.push(b'error=one more\n')
    assert raised.value.name == 'overload'


def test_sent_ordered_lines_no_longer_count_towards_the_cap():
    queue = LatestValueQueue()
    line = b'values={' + b' ' * 1014 + b'}\n'
    for _ in range(200):
        queue.push(line)
        assert queue.pop() == line


def test_conflatable_lines_never_overload():
    queue = LatestValueQueue()
    for i in range(200):
        queue.push(b'imu.compass.calibration.points=[' + b'1, ' * 500 + b'%d]\n' % i)
    assert len(queue) == 1
