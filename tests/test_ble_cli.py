"""
The BLE command-line tool: scan, trust, list, values, watch and set, run end
to end over the in-memory link against a real server. Its own client key and
the pilots it trusts live in a per-user file readable only by its owner.
"""
import os
import stat

import pytest

pytest.importorskip('cryptography')

from ble.client_store import ClientStore


def test_client_file_holds_the_key_and_trusted_pilots_and_only_its_owner_can_read_it(tmp_path):
    path = str(tmp_path / 'home' / '.pypilot' / 'ble_client.json')
    store = ClientStore.load_or_create(path)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    pilot_key = store.identity  # any P-256 key will do as a pilot identity here
    store.add_pilot(pilot_key.public_key(), address='02:00:00:00:00:01', label='boat', now=5.0)

    again = ClientStore.load_or_create(path)
    assert again.identity.private_numbers() == store.identity.private_numbers()
    [pilot] = again.pilots.values()
    assert pilot['label'] == 'boat' and pilot['address'] == '02:00:00:00:00:01' and pilot['trusted'] == 5.0
    assert again.pilot_public_key(pilot).public_numbers() == pilot_key.public_key().public_numbers()
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert os.listdir(os.path.dirname(path)) == ['ble_client.json']  # no temporary file left


def test_client_file_left_readable_by_others_is_made_owner_only_on_load(tmp_path):
    path = str(tmp_path / 'ble_client.json')
    ClientStore.load_or_create(path)
    os.chmod(path, 0o644)
    ClientStore.load_or_create(path)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_corrupt_client_file_is_refused_with_a_clear_message(tmp_path):
    path = str(tmp_path / 'ble_client.json')
    with open(path, 'w') as f:
        f.write('{not json')
    with pytest.raises(Exception, match='invalid'):
        ClientStore.load_or_create(path)


# -- the commands, end to end over the in-memory link to a real server ---------

import io  # noqa: E402

from test_ble_connect import Pilot, new_key  # noqa: E402

from ble import cli  # noqa: E402
from ble.client_link import MemoryClientLink  # noqa: E402
from ble.reference_client import BLEClient  # noqa: E402
from ble.trust_store import fingerprint  # noqa: E402

ADDRESS = 'B8:27:EB:00:00:01'


class Tool:
    '''runs the command-line tool against one pilot, with its own client file'''

    def __init__(self, pilot, tmp_path, pump=None):
        self.pilot = pilot
        self.path = str(tmp_path / 'client' / 'ble_client.json')
        self.link = MemoryClientLink(pump=pump or pilot.poll)
        self.link.add_pilot(pilot.link, ADDRESS, 'pypilot', fingerprint(pilot.identity))
        self.codes = []  # what the user types at the trust code prompt

    def store(self):
        return ClientStore.load_or_create(self.path)

    def prompt(self, text):
        self.prompts.append(text)
        if not self.codes:
            raise EOFError
        code = self.codes.pop(0)
        return code() if callable(code) else code

    def __call__(self, *args):
        self.out, self.err, self.prompts = io.StringIO(), io.StringIO(), []
        self.status = cli.main(['--file', self.path, *args], link=self.link,
                               out=self.out, err=self.err, prompt=self.prompt)
        return self.out.getvalue()


@pytest.fixture
def pilot(real_server):
    return Pilot(real_server)


@pytest.fixture
def tool(pilot, tmp_path):
    return Tool(pilot, tmp_path)


def trusted_tool(real_server, tmp_path, **kwargs):
    '''a tool whose client is already trusted by the pilot (and trusts it)'''
    store = ClientStore.load_or_create(str(tmp_path / 'client' / 'ble_client.json'))
    pilot = Pilot(real_server, trusted=[store.identity])
    store.add_pilot(pilot.identity, ADDRESS, label='boat')
    return Tool(pilot, tmp_path, **kwargs)


def test_scan_shows_the_pilot_and_that_it_is_not_trusted_yet(tool):
    out = tool('scan')
    assert tool.status == 0
    assert ADDRESS in out and 'pypilot' in out and 'not trusted' in out
    assert fingerprint(tool.pilot.identity)[:4].hex() in out


def test_trust_prompts_for_the_code_shows_progress_and_stores_the_pilot(tool):
    tool.codes = [lambda: tool.pilot.bridge.trust.code.value]
    out = tool('trust', ADDRESS, '--name', 'chart table laptop', '--label', 'boat')
    assert tool.status == 0, tool.err.getvalue()
    assert 'trust code' in tool.prompts[0]
    assert '20/20' in out and 'trusted' in out

    [entry] = tool.store().pilots.values()
    assert entry['label'] == 'boat' and entry['address'] == ADDRESS
    assert ClientStore.pilot_public_key(entry).public_numbers() == tool.pilot.identity.public_numbers()
    [client] = [c for c in tool.pilot.bridge.trust_store.clients.values()
                if c['name'] == 'chart table laptop']

    assert 'boat' in tool('list') and fingerprint(tool.pilot.identity).hex()[:16] in tool.out.getvalue()
    out = tool('scan')
    assert 'trusted as boat' in out and 'not trusted' not in out
    assert 'ap.enabled = false' in tool('values')


def test_watch_prints_each_update_of_the_named_values(real_server, tmp_path):
    def pump():
        tool.pilot.poll()
        if 'ap.enabled = false' in tool.out.getvalue() and not tcp.lines:
            tcp.set('ap.enabled', True)  # someone else engages the autopilot
            tcp.lines.append('sent')
    tool = trusted_tool(real_server, tmp_path, pump=pump)
    tcp = real_server.raw_client()
    out = tool('watch', 'ap.enabled', '-n', '2')
    assert tool.status == 0, tool.err.getvalue()
    assert out.splitlines() == ['ap.enabled = false', 'ap.enabled = true']


def test_set_changes_a_value_on_the_pilot_and_shows_the_result(real_server, tmp_path):
    tool = trusted_tool(real_server, tmp_path)
    tcp = real_server.raw_client()
    tcp.watch('ap.enabled', 'test.text')
    out = tool('set', '-p', 'boat', 'ap.enabled=true', 'test.text=hello there')
    assert tool.status == 0, tool.err.getvalue()
    assert 'ap.enabled = true' in out and 'test.text = "hello there"' in out
    tool.pilot.pump(lambda: tcp.values.get('ap.enabled') is True
                    and tcp.values.get('test.text') == 'hello there', tcp.receive)


def test_set_reports_what_the_pilot_refuses(real_server, tmp_path):
    tool = trusted_tool(real_server, tmp_path)
    tool('set', 'ble.status=hacked')
    assert tool.status == 1
    assert 'not writable' in tool.err.getvalue()


# -- alerts are reported with a clear message ---------------------------------

def test_a_pilot_with_a_different_identity_is_refused_as_identity_changed(pilot, tool):
    store = tool.store()
    store.add_pilot(new_key().public_key(), ADDRESS, label='boat')  # trusted before a reflash
    pilot_store = pilot.bridge.trust_store
    pilot_store.add_client(store.identity.public_key(), name='laptop')
    tool('values')
    assert tool.status == 1
    assert 'pilot identity changed' in tool.err.getvalue()
    assert tool.out.getvalue() == ''


def test_a_pilot_that_does_not_trust_this_client_is_reported_as_not_trusted(pilot, tool):
    tool.store().add_pilot(pilot.identity, ADDRESS, label='boat')
    tool('watch', 'ap.enabled', '-n', '1')
    assert tool.status == 1
    assert 'not trusted' in tool.err.getvalue()


def test_a_second_trust_request_while_one_is_pending_is_reported_as_busy(pilot, tool):
    first = BLEClient.request_trust(pilot.link.connect(), new_key(), 'phone')
    pilot.pump(lambda: first.trust_pending, first.poll)
    tool('trust', ADDRESS)
    assert tool.status == 1
    assert 'busy' in tool.err.getvalue()
    assert tool.prompts == []  # never asked for a code


def test_a_wrong_trust_code_is_reported_and_nothing_is_stored(pilot, tool):
    tool.codes = ['12345', lambda: f'{(int(pilot.bridge.trust.code.value) + 1) % 10 ** 6:06d}']
    tool('trust', ADDRESS)
    assert tool.status == 1
    assert 'a trust code is 6 digits' in tool.err.getvalue()
    assert 'trust failed: the trust code was wrong' in tool.err.getvalue()
    assert tool.store().pilots == {}


def test_giving_up_at_the_code_prompt_ends_the_request(pilot, tool):
    tool('trust', ADDRESS)
    assert tool.status == 1
    assert 'no trust code entered' in tool.err.getvalue()
    pilot.pump(lambda: pilot.bridge.trust.pending is None)


def test_commands_need_a_trusted_pilot(tool):
    tool('values')
    assert tool.status == 1 and 'no pilot is trusted yet' in tool.err.getvalue()
