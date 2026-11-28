"""pypilot_ble: check and debug a pilot over Bluetooth LE without an app.

  pypilot_ble scan                       pilots in range and whether each is trusted
  pypilot_ble trust ADDRESS [--name N]   make a trust request; prompts for the trust code
  pypilot_ble list                       the pilots this client trusts
  pypilot_ble values [-p PILOT]          every value on the pilot
  pypilot_ble watch NAME... [-p PILOT]   print each update of these values
  pypilot_ble set NAME=VALUE... [-p PILOT]

The client key and the trusted pilots live in a per-user file
(~/.pypilot/ble_client.json, mode 0600). PILOT is a label, an address or
the start of a pilot identity fingerprint; it may be left out when only
one pilot is trusted. A refused or failed connection is reported with the
alert's meaning (for example "pilot identity changed").
"""
import argparse
import json
import sys
import time

from . import trust
from .client_store import ClientStore, ClientStoreError
from .reference_client import BLEClient

ALERT_MESSAGES = {
    'protocol': 'protocol error: the pilot and this client disagree about the protocol',
    'version': 'version: the pilot speaks a different version of the BLE protocol',
    'not-trusted': 'not trusted: the pilot does not trust this client; make a trust request with "trust"',
    'identity': 'pilot identity changed: this is not the pilot that was trusted, so it will not be used. '
                'If the pilot was reinstalled or replaced, make a new trust request with "trust"',
    'busy': 'busy: the pilot has as many clients as it accepts, or another trust request is pending; '
            'try again later',
    'rate-limited': 'rate-limited: too many trust requests; wait and try again',
    'ignored': 'ignored: the pilot ignores trust requests from this device for now',
    'expired': 'expired: the trust code was not entered in time; make a new trust request',
    'trust-failed': 'trust failed: the trust code was wrong; make a new trust request',
    'timeout': 'timeout: the handshake took too long',
    'decrypt': 'decrypt: a record failed to verify; the connection may have been tampered with',
    'revoked': 'revoked: the pilot no longer trusts this client',
    'overload': 'overload: more was sent than the pilot could queue',
    'internal': 'internal error on the pilot',
}


class Failure(Exception):
    '''ends the command with this message and exit status 1'''


def alert_message(alert):
    if alert is None:
        return 'the pilot closed the connection'
    message = ALERT_MESSAGES.get(alert.name, f'alert {alert.name}')
    if alert.name in ('protocol', 'internal') and alert.detail:
        message += f' ({alert.detail})'
    return message


def short_fingerprint(fpr_hex):
    '''the first 8 bytes of a pilot identity fingerprint, as hex'''
    return fpr_hex[:16]


def parse_value(text):
    '''JSON if it parses, else a string (as pypilot_client does)'''
    try:
        json.loads(text)
        return text
    except ValueError:
        return json.dumps(text)


class Tool:
    def __init__(self, args, link, out, err, prompt):
        self.args = args
        self.link = link
        self.out = out
        self.err = err
        self.prompt = prompt
        self.store = ClientStore.load_or_create(args.file)
        self.errors = []  # error= lines from the pilot

    def print(self, *text, end='\n'):
        print(*text, file=self.out, end=end)
        self.out.flush()

    # -- connections ------------------------------------------------------

    def run_until(self, client, done, timeout=None):
        '''poll the link and client until done(); Failure on alert, close or timeout'''
        deadline = time.monotonic() + (self.args.timeout if timeout is None else timeout)
        while not done():
            if client.closed:
                raise Failure(alert_message(client.alert))
            if time.monotonic() > deadline:
                raise Failure('timed out waiting for the pilot')
            self.link.wait(.02)
            client.poll()

    def connect(self, address):
        try:
            return self.link.connect(address)
        except (ConnectionError, OSError) as e:
            raise Failure(f'cannot connect to {address}: {e}') from e

    def pilot(self):
        '''the trusted pilot named by --pilot (or the only one)'''
        pilots = self.store.pilots
        wanted = self.args.pilot
        if wanted is None:
            if len(pilots) != 1:
                raise Failure('no pilot is trusted yet; use "scan" and "trust"' if not pilots else
                              'several pilots are trusted; choose one with --pilot')
            return next(iter(pilots.values()))
        matches = [p for fpr, p in pilots.items()
                   if wanted in (p['label'], p['address']) or fpr.startswith(wanted.lower().replace(':', ''))]
        if len(matches) != 1:
            raise Failure(f'no trusted pilot {wanted!r}' if not matches else f'{wanted!r} matches several pilots')
        return matches[0]

    def session(self):
        '''an established connection to the trusted pilot'''
        pilot = self.pilot()
        client = BLEClient(self.connect(pilot['address']), self.store.identity,
                           ClientStore.pilot_public_key(pilot))
        self.run_until(client, lambda: client.established)
        return client

    def lines(self, client):
        '''(name, value) pairs received; error lines are reported on stderr'''
        client.poll()
        while True:
            line = client.readline()
            if not line:
                return
            name, _, data = line.rstrip('\n').partition('=')
            if name == 'error':
                self.errors.append(data)
                print('pilot:', data, file=self.err)
                continue
            try:
                yield name, json.loads(data)
            except ValueError:
                yield name, data

    def show(self, name, value):
        self.print(name, '=', json.dumps(value))

    # -- the commands -----------------------------------------------------

    def scan(self):
        try:
            found = self.link.scan(self.args.timeout)
        except (ConnectionError, OSError) as e:
            raise Failure(str(e)) from e
        if not found:
            self.print('no pilots found')
        for advert in found:
            prefix = advert.fingerprint_prefix.hex() if advert.fingerprint_prefix else None
            trusted = [p for fpr, p in self.store.pilots.items() if prefix and fpr.startswith(prefix)]
            if trusted:
                state = 'trusted as ' + (trusted[0]['label'] or trusted[0]['address'])
            else:
                state = 'not trusted'
            self.print(f'{advert.address}  {advert.name or "?":16}  {prefix or "????????"}  {state}')

    def trust(self):
        address = self.args.address
        name = self.args.name or self.store.name
        client = BLEClient.request_trust(self.connect(address), self.store.identity, name)
        self.run_until(client, lambda: client.trust_pending is not None)
        self.print(f'Trust request sent to {address} as "{name}". '
                   f'The pilot shows a trust code for {client.trust_pending} s.')
        while True:
            try:
                code = self.prompt('Enter the trust code: ').strip()
            except EOFError:
                client.close()
                raise Failure('no trust code entered') from None
            if len(code) == 6 and code.isdigit():
                break
            print('a trust code is 6 digits', file=self.err)
        client.enter_code(code)

        shown = [-1]

        def progress():
            done = client.handshake.round
            if done != shown[0]:
                shown[0] = done
                self.print(f'\rchecking the trust code: {done}/{trust.ROUNDS}', end='')
            return client.established
        try:
            self.run_until(client, progress)
        finally:
            self.print()
        for fpr, pilot in list(self.store.pilots.items()):
            if pilot['address'] == address:  # a re-trusted pilot replaces the old entry
                del self.store.pilots[fpr]
        fpr = self.store.add_pilot(client.pilot_identity, address, self.args.label or '')
        self.print(f'trusted pilot {short_fingerprint(fpr)} at {address}')
        client.close()
        client.flush()

    def list(self):
        if not self.store.pilots:
            self.print('no trusted pilots')
        for fpr, p in sorted(self.store.pilots.items(), key=lambda item: item[1]['label']):
            when = time.strftime('%Y-%m-%d %H:%M', time.localtime(p['trusted']))
            self.print(f'{p["label"] or "-":16}  {p["address"]}  {short_fingerprint(fpr)}  trusted {when}')

    def values(self):
        client = self.session()
        client.write('watch={"values": true}\n')
        names = None
        received = {}

        def collect():
            nonlocal names
            for name, value in self.lines(client):
                if name == 'values' and names is None:
                    names = sorted(value)
                    client.write('watch=' + json.dumps({n: True for n in names}) + '\n')
                elif name != 'values':
                    received[name] = value
            return names is not None and set(names) <= set(received)
        try:
            self.run_until(client, collect)
        except Failure:
            if names is None or client.closed:
                raise
            print(f'{len(set(names) - set(received))} values did not arrive', file=self.err)
        for name in names:
            if name in received:
                self.show(name, received[name])
        client.close()
        client.flush()

    def watch(self):
        client = self.session()
        client.write('watch=' + json.dumps({n: True for n in self.args.names}) + '\n')
        count = 0

        def show_updates():
            nonlocal count
            for name, value in self.lines(client):
                self.show(name, value)
                count += 1
            return self.args.count and count >= self.args.count
        try:
            self.run_until(client, show_updates, timeout=float('inf'))
        except KeyboardInterrupt:
            pass
        client.close()
        client.flush()

    def set(self):
        sets = {}
        for arg in self.args.assignments:
            name, eq, value = arg.partition('=')
            if not eq:
                raise Failure(f'{arg!r} is not NAME=VALUE')
            sets[name] = parse_value(value)
        client = self.session()
        for name, value in sets.items():
            client.write(f'{name}={value}\n')
        client.write('watch=' + json.dumps({n: True for n in sets}) + '\n')
        received = {}

        def collect():
            for name, value in self.lines(client):
                received[name] = value
            return set(sets) <= set(received) or self.errors
        self.run_until(client, collect)
        for name in sets:
            if name in received:
                self.show(name, received[name])
        client.close()
        client.flush()
        if self.errors:
            raise Failure('the pilot refused: ' + '; '.join(self.errors))


def parser():
    p = argparse.ArgumentParser(prog='pypilot_ble', description='pypilot over Bluetooth LE')
    p.add_argument('--file', help='client file (default ~/.pypilot/ble_client.json)')
    p.add_argument('--timeout', type=float, default=10, help='seconds to wait for the pilot')
    sub = p.add_subparsers(dest='command', required=True)
    sub.add_parser('scan', help='pilots in range and whether each is trusted')
    t = sub.add_parser('trust', help='make a trust request; prompts for the trust code')
    t.add_argument('address')
    t.add_argument('--name', help='the client name the pilot shows (default: host name)')
    t.add_argument('--label', help='a label for this pilot in the client file')
    sub.add_parser('list', help='the pilots this client trusts')
    for name, help in (('values', 'every value on the pilot'),
                       ('watch', 'print each update of the named values'),
                       ('set', 'set values (NAME=VALUE)')):
        c = sub.add_parser(name, help=help)
        c.add_argument('-p', '--pilot', help='label, address or fingerprint of a trusted pilot')
        if name == 'watch':
            c.add_argument('names', nargs='+', metavar='NAME')
            c.add_argument('-n', '--count', type=int, default=0, help='stop after this many updates')
        elif name == 'set':
            c.add_argument('assignments', nargs='+', metavar='NAME=VALUE')
    return p


def main(argv=None, link=None, out=None, err=None, prompt=input):
    '''run one command; returns the exit status. link: a client_link.ClientLink (default bleak)'''
    out = out or sys.stdout
    err = err or sys.stderr
    args = parser().parse_args(argv)
    try:
        if link is None and args.command != 'list':
            try:
                from .bleak_link import BleakLink
            except ImportError as e:
                raise Failure(f'bleak is needed to reach a pilot ({e}); pip install bleak') from e
            link = BleakLink()
        tool = Tool(args, link, out, err, prompt)
        getattr(tool, args.command)()
    except (Failure, ClientStoreError) as e:
        print('error:', e, file=err)
        return 1
    except KeyboardInterrupt:
        return 130
    finally:
        if link is not None and hasattr(link, 'close'):
            link.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
