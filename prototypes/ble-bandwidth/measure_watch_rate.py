#!/usr/bin/env python3
# THROWAWAY PROTOTYPE - delete once the BLE transport spec has its numbers.
#
# Connects to a running pypilot over TCP, applies the watches a real client
# screen uses, records every line the server sends, then reports:
#   - bytes/s per value and in total (what the BLE transport would have to carry)
#   - the same after record framing (19 bytes per AES-GCM record)
#   - the same after raw deflate, flushed per record (to judge compression)
#   - a simulation of "latest value wins" at a BLE budget, showing how far each
#     value's update rate drops and how stale values get
#
# Only needs the Python standard library, so it runs on the pilot or on a laptop
# connected to the boat's Wi-Fi.
#
#   python3 measure_watch_rate.py --host 10.10.10.1 --profile calibration-compass
#   python3 measure_watch_rate.py --profile all --budget 5000

import argparse
import collections
import json
import socket
import time
import zlib

RECORD_OVERHEAD = 2 + 1 + 16  # length, type, AES-GCM tag
RECORD_MAX = 240              # plaintext bytes per record
RECORD_WINDOW = 0.05          # seconds of lines batched into one record

T = True  # continuous watch, as the web client's default period=true

# Watches copied from web/static/*.js so the numbers reflect real screens.
PROFILES = {
    # pypilot_control.js: always-on watches plus the Control tab
    'control': {
        'ap.enabled': T, 'ap.mode': T, 'ap.modes': T, 'ap.tack.timeout': .25,
        'ap.tack.state': T, 'ap.tack.direction': T, 'ap.heading_command': .5,
        'rudder.source': T, 'profile': T, 'profiles': T, 'ap.pilot': T,
        'imu.error': T, 'imu.warning': T, 'servo.controller': T, 'servo.flags': T,
        'ap.heading': .5,
    },
    # pypilot_control.js Calibration tab
    'calibration-tab': {
        'ap.enabled': T, 'ap.mode': T, 'imu.error': T, 'imu.warning': T,
        'imu.heading': .5, 'imu.pitch': .5, 'imu.roll': .5, 'rudder.angle': .5,
        'imu.heading_offset': .5, 'imu.alignmentQ': .5, 'imu.alignmentCounter': .25,
        'imu.compass.calibration.locked': T, 'imu.accel.calibration.locked': T,
        'rudder.offset': T, 'rudder.scale': T, 'rudder.nonlinearity': T, 'rudder.range': T,
    },
}

def calibration_plot(current):
    # calibration_plot.js
    w = {'imu.error': T, 'imu.warning': T}
    for plot in ('accel', 'compass'):
        for suffix in ('.calibration', '.calibration.age', '.calibration.log', '.calibration.warning'):
            w['imu.' + plot + suffix] = T
    for suffix in ('', '.calibration.sigmapoints', '.calibration.points'):
        w['imu.' + current + suffix] = .25
    return w

PROFILES['calibration-compass'] = calibration_plot('compass')
PROFILES['calibration-accel'] = calibration_plot('accel')
# 'all' (pypilot_client.js: every listed value at 1 s) is built after the values list arrives.


def connect(host, port):
    s = socket.create_connection((host, port), timeout=5)
    s.settimeout(0.2)
    return s


def read_lines(sock, buf, on_line):
    try:
        data = sock.recv(65536)
    except socket.timeout:
        return buf
    if not data:
        raise ConnectionError('pypilot closed the connection')
    buf += data
    while b'\n' in buf:
        line, buf = buf.split(b'\n', 1)
        on_line(line + b'\n')
    return buf


def get_values_list(sock):
    sock.sendall(b'watch={"values": true}\n')
    buf, found = b'', {}
    deadline = time.monotonic() + 5
    def on_line(line):
        if line.startswith(b'values='):
            found['msg'] = line
    while 'msg' not in found and time.monotonic() < deadline:
        buf = read_lines(sock, buf, on_line)
    if 'msg' not in found:
        raise RuntimeError('no values= list from pypilot within 5 s')
    sock.sendall(b'watch={"values": false}\n')
    return found['msg']


def record(sock, watches, duration):
    sock.sendall(('watch=' + json.dumps(watches) + '\n').encode())
    events = []  # (t, name, line)
    t0 = time.monotonic()
    buf = b''
    def on_line(line):
        name = line.split(b'=', 1)[0].decode(errors='replace')
        events.append((time.monotonic() - t0, name, line))
    while time.monotonic() - t0 < duration:
        buf = read_lines(sock, buf, on_line)
    return events


def batch_records(events, duration):
    """Group lines into records the way a stream transport would: everything in a
    RECORD_WINDOW, split at RECORD_MAX bytes. Returns a list of plaintext records."""
    records, window_end, current = [], RECORD_WINDOW, b''
    for t, _, line in events:
        while t >= window_end:
            if current:
                records.append(current)
                current = b''
            window_end += RECORD_WINDOW
        current += line
        while len(current) >= RECORD_MAX:
            records.append(current[:RECORD_MAX])
            current = current[RECORD_MAX:]
    if current:
        records.append(current)
    return records


def deflated_size(records):
    c = zlib.compressobj(6, zlib.DEFLATED, -15)
    return sum(len(c.compress(r) + c.flush(zlib.Z_SYNC_FLUSH)) for r in records)


def simulate_conflation(events, duration, budget):
    """Latest value wins: pending lines are kept per name (a newer line replaces the
    older one); the link sends budget bytes/s (plus record overhead), always picking
    the pending name that has gone longest without being sent, so small values
    are not starved by large ones."""
    pending = {}  # name -> (t_produced, line)
    last_sent = collections.defaultdict(lambda: -1.0)
    delivered = collections.defaultdict(list)  # name -> [age at delivery]
    sent_bytes, credit, t, i = 0, 0.0, 0.0, 0
    step = 0.01
    while t < duration or pending:
        while i < len(events) and events[i][0] <= t:
            et, name, line = events[i]
            pending[name] = (et, line)  # replace any older update for this name
            i += 1
        credit = min(credit + budget * step, budget * 0.2)  # small burst allowance
        while pending:
            name = min(pending, key=lambda n: last_sent[n])
            et, line = pending[name]
            cost = len(line) + RECORD_OVERHEAD * len(line) / RECORD_MAX
            if cost > credit and credit < budget * 0.2:
                break
            credit -= cost
            sent_bytes += len(line)
            delivered[name].append(t - et)
            last_sent[name] = t
            del pending[name]
        t += step
        if t > duration * 3:  # link can't keep up at all
            break
    return delivered, sent_bytes


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--host', default='localhost')
    p.add_argument('--port', type=int, default=23322)
    p.add_argument('--profile', default='calibration-compass',
                   choices=sorted(PROFILES) + ['all'])
    p.add_argument('--duration', type=float, default=30, help='seconds to record')
    p.add_argument('--budget', type=float, default=5000,
                   help='BLE payload budget in bytes/s for the conflation simulation')
    args = p.parse_args()

    sock = connect(args.host, args.port)
    values_msg = get_values_list(sock)
    print('values= list: %d bytes (sent once per connection, and again when values are registered)'
          % len(values_msg))

    if args.profile == 'all':
        names = json.loads(values_msg.split(b'=', 1)[1])
        watches = {n: 1 for n in names}
    else:
        watches = PROFILES[args.profile]

    print('recording profile %r (%d watches) for %.0f s ...' % (args.profile, len(watches), args.duration))
    events = record(sock, watches, args.duration)
    sock.close()
    # the first second contains the initial snapshot of every watched value; report it separately
    initial = [e for e in events if e[0] < 1.0]
    steady = [(t - 1.0, n, l) for t, n, l in events if t >= 1.0]
    dur = args.duration - 1.0

    per_name = collections.defaultdict(lambda: [0, 0])
    for _, name, line in steady:
        per_name[name][0] += 1
        per_name[name][1] += len(line)

    print('\ninitial snapshot: %d lines, %d bytes' % (len(initial), sum(len(e[2]) for e in initial)))
    print('\nsteady state, per value:')
    print('  %-45s %8s %10s %8s' % ('value', 'Hz', 'bytes/s', 'avg len'))
    for name, (n, b) in sorted(per_name.items(), key=lambda kv: -kv[1][1]):
        print('  %-45s %8.2f %10.0f %8.0f' % (name, n / dur, b / dur, b / n))

    raw = sum(len(e[2]) for e in steady)
    records = batch_records(steady, dur)
    framed = raw + RECORD_OVERHEAD * len(records)
    deflated = deflated_size(records) + RECORD_OVERHEAD * len(records)
    print('\ntotals (bytes/s):')
    print('  raw pypilot protocol      %8.0f' % (raw / dur))
    print('  framed (%d records/s)    %8.0f' % (len(records) / dur, framed / dur))
    print('  framed + raw deflate      %8.0f   (%.0f%% of framed)' % (deflated / dur, 100 * deflated / max(framed, 1)))

    delivered, _ = simulate_conflation(steady, dur, args.budget)
    print('\n"latest value wins" at %.0f bytes/s:' % args.budget)
    print('  %-45s %10s %10s %10s' % ('value', 'offered Hz', 'sent Hz', 'max age s'))
    for name, (n, b) in sorted(per_name.items(), key=lambda kv: -kv[1][1]):
        ages = delivered.get(name, [])
        print('  %-45s %10.2f %10.2f %10.2f' % (name, n / dur, len(ages) / dur, max(ages) if ages else float('nan')))


if __name__ == '__main__':
    main()
