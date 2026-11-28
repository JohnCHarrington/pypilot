"""The web UI's Bluetooth page (/bluetooth).

Two seams:
  - the Flask route, imported with stand-in flask/flask_socketio modules
    (Flask is not a test dependency);
  - the page itself (templates/bluetooth.html + static/bluetooth.js), loaded
    in headless Chrome with a fake socket.io that plays the web server's
    events and records what the page sends. Skipped without Chrome.
"""
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import types

import pytest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
WEB = os.path.join(REPO, 'web')


# ---------------------------------------------------------------- the route

class FakeFlask:
    def __init__(self, name):
        self.routes = {}
        self.config = {}
        self.jinja_env = types.SimpleNamespace(globals={})

    def route(self, path, **kwargs):
        def register(f):
            self.routes[path] = f
            return f
        return register


def fake_module(name, **attrs):
    module = types.ModuleType(name)
    module.__dict__.update(attrs)
    return module


@pytest.fixture
def web_module(monkeypatch, tmp_path):
    rendered = []

    def render_template(template, **kwargs):
        rendered.append((template, kwargs))
        return template

    class SocketIO:
        async_mode = 'threading'

        def __init__(self, *args, **kwargs):
            pass

        def on_namespace(self, namespace):
            pass

        def start_background_task(self, target):
            pass  # no pypilot server connection in this test

    class Namespace:
        def __init__(self, namespace):
            pass

    class Payload:
        max_decode_packets = 16

    stubs = {
        'flask': fake_module('flask', Flask=FakeFlask, render_template=render_template, request=None,
                             has_request_context=lambda: False),
        'flask_socketio': fake_module('flask_socketio', Namespace=Namespace, SocketIO=SocketIO, emit=None),
        'engineio': fake_module('engineio'),
        'engineio.payload': fake_module('engineio.payload', Payload=Payload),
    }
    for name, module in stubs.items():
        monkeypatch.setitem(sys.modules, name, module)
    for name in ('web', 'gettext_helper', 'tinypilot'):
        monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setattr(sys, 'argv', ['web.py', '8123'])
    monkeypatch.syspath_prepend(WEB)
    web = importlib.import_module('web')
    web.rendered = rendered
    return web


def test_bluetooth_route_renders_the_bluetooth_page_with_the_web_port(web_module):
    assert web_module.app.routes['/bluetooth']() == 'bluetooth.html'
    template, kwargs = web_module.rendered[-1]
    assert kwargs['pypilot_web_port'] == 8123


# ----------------------------------------------------------------- the page

CHROME = next(filter(None, map(shutil.which, ('google-chrome', 'chromium', 'chromium-browser'))), None)

# Stands in for socket.io: the page's io.connect() gets this socket. A
# scenario plays server events with serve(event, data) and reads what the
# page sent with sent() (the raw pypilot protocol lines).
FAKE_SOCKET_IO = '''<script>
var fake_socket = {handlers: {}, emitted: [],
    on: function(event, f) { this.handlers[event] = f; },
    emit: function(event, message) { if (event == 'pypilot') this.emitted.push(message); }};
var io = {connect: function() { return fake_socket; }};
function serve(event, data) {
    fake_socket.handlers[event](data === undefined ? undefined : JSON.stringify(data)); }
function sent() { return fake_socket.emitted; }
</script>'''

BLE_VALUES = {name: {'type': 'JSONValue'} for name in (
    'ble.status', 'ble.name', 'ble.identity', 'ble.trust.request', 'ble.trust.code',
    'ble.trust.clients', 'ble.sessions')}
BLE_VALUES.update({
    'ble.enabled': {'type': 'BooleanProperty', 'writable': True},
    'ble.max_clients': {'type': 'RangeProperty', 'min': 1, 'max': 5, 'writable': True},
    'ble.trust.deny': {'type': 'JSONValue', 'writable': True},
    'ble.trust.revoke': {'type': 'JSONValue', 'writable': True},
    'ap.enabled': {'type': 'BooleanProperty'},
})


def render_page(scenario, tmp_path):
    '''the Bluetooth page with the fake socket.io, running scenario (JS) once
    the page is ready; returns what the scenario passed to report()'''
    import jinja2
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(os.path.join(WEB, 'templates')))
    html = env.get_template('bluetooth.html').render(_=lambda s: s, pypilot_web_port=8000,
                                                     async_mode='threading')
    static = 'file://' + os.path.join(WEB, 'static') + '/'
    html, count = re.subn(r'<script[^>]*src="static/socket.io.min.js"[^>]*></script>', FAKE_SOCKET_IO, html)
    assert count == 1, 'the page loads socket.io'
    html = html.replace('src="static/', 'src="' + static).replace('href="static/', 'href="' + static)
    html = html.replace('</body>', '''<pre id="test_report"></pre><script>
function report(result) { document.getElementById('test_report').textContent = JSON.stringify(result); }
$(function() { setTimeout(function() {
    try { SCENARIO } catch (e) { report({error: String(e) + ' ' + e.stack}); } }, 0); });
</script></body>'''.replace('SCENARIO', scenario))
    page = tmp_path / 'bluetooth.html'
    page.write_text(html)
    dom = subprocess.run([CHROME, '--headless', '--no-sandbox', '--disable-gpu', '--allow-file-access-from-files',
                          '--virtual-time-budget=2000', '--dump-dom', page.as_uri()],
                         capture_output=True, text=True, timeout=60).stdout
    match = re.search(r'<pre id="test_report">(.*?)</pre>', dom, re.S)
    assert match and match.group(1), 'the scenario reported nothing:\n' + dom[-2000:]
    import html as html_module
    result = json.loads(html_module.unescape(match.group(1)))
    assert 'error' not in result, result.get('error')
    return result


needs_chrome = pytest.mark.skipif(not CHROME, reason='needs headless Chrome')


@needs_chrome
def test_page_says_bluetooth_is_unavailable_when_the_server_has_no_ble_values(tmp_path):
    result = render_page('''
        serve('pypilot_values', {'ap.enabled': {'type': 'BooleanProperty'}});
        report({unavailable: $('#ble_unavailable').is(':visible'),
                controls: $('#ble_controls').is(':visible'),
                sent: sent()});
    ''', tmp_path)
    assert result == {'unavailable': True, 'controls': False, 'sent': []}


def watched(lines):
    names = {}
    for line in lines:
        if line.startswith('watch='):
            names.update(json.loads(line[len('watch='):]))
    return {name for name, period in names.items() if period is not False}


@needs_chrome
def test_page_watches_the_ble_values_and_shows_settings_status_and_identity(tmp_path):
    result = render_page('''
        serve('pypilot_values', BLE_VALUES);
        serve('pypilot', {'ble.enabled': true, 'ble.name': 'Seabird', 'ble.max_clients': 3,
                          'ble.status': 'advertising, 1 of 3 clients connected',
                          'ble.identity': 'ab12 cd34 ef56'});
        report({sent: sent(), unavailable: $('#ble_unavailable').is(':visible'),
                enabled: $('#ble_enabled').prop('checked'), name: $('#ble_name').val(),
                max_clients: $('#ble_max_clients').val(), status: $('#ble_status').text(),
                identity: $('#ble_identity').text()});
    '''.replace('BLE_VALUES', json.dumps(BLE_VALUES)), tmp_path)
    assert watched(result.pop('sent')) == {
        'ble.enabled', 'ble.name', 'ble.max_clients', 'ble.status', 'ble.identity', 'ble.sessions',
        'ble.trust.request', 'ble.trust.code', 'ble.trust.clients'}
    assert result == {'unavailable': False, 'enabled': True, 'name': 'Seabird', 'max_clients': '3',
                      'status': 'advertising, 1 of 3 clients connected', 'identity': 'ab12 cd34 ef56'}


def scenario(js):
    return js.replace('BLE_VALUES', json.dumps(BLE_VALUES))


@needs_chrome
def test_settings_controls_set_enabled_name_and_client_cap(tmp_path):
    result = render_page(scenario('''
        serve('pypilot_values', BLE_VALUES);
        serve('pypilot', {'ble.enabled': false, 'ble.name': 'Seabird', 'ble.max_clients': 3});
        var before = sent().length;
        $('#ble_enabled').prop('checked', true).trigger('change');
        $('#ble_name').val('Night "watch"').trigger('change');
        $('#ble_max_clients').val('5').trigger('change');
        report({sent: sent().slice(before)});
    '''), tmp_path)
    assert result['sent'] == ['ble.enabled=true', 'ble.name="Night \\"watch\\""', 'ble.max_clients=5']


HOSTILE = '<img src=x onerror="window.pwned=1">'


@needs_chrome
def test_pending_trust_request_shows_requester_code_and_time_left_and_denies_by_address(tmp_path):
    result = render_page(scenario('''
        ble_page.now = function() { return 1000; };
        serve('pypilot_values', BLE_VALUES);
        serve('pypilot', {'ble.trust.request': {'name': HOSTILE, 'address': 'AA:BB:CC:DD:EE:FF', 'expires': 1065},
                          'ble.trust.code': '042917'});
        var shown = {visible: $('#ble_request').is(':visible'), name: $('#ble_request_name').text(),
                     address: $('#ble_request_address').text(), code: $('#ble_trust_code').text(),
                     time_left: $('#ble_time_left').text(), images: $('#ble_request img').length};
        ble_page.now = function() { return 1059.5; };
        ble_page.tick();
        shown.later = $('#ble_time_left').text();
        ble_page.now = function() { return 1070; };
        ble_page.tick();
        shown.expired = $('#ble_time_left').text();
        var before = sent().length;
        $('#ble_deny').click();
        shown.sent = sent().slice(before);
        serve('pypilot', {'ble.trust.request': '', 'ble.trust.code': ''});
        shown.after = $('#ble_request').is(':visible');
        shown.pwned = !!window.pwned;
        report(shown);
    ''').replace('HOSTILE', json.dumps(HOSTILE)), tmp_path)
    assert result == {'visible': True, 'name': HOSTILE, 'address': 'AA:BB:CC:DD:EE:FF', 'code': '042917',
                      'time_left': '1:05', 'images': 0, 'later': '0:05', 'expired': '0:00',
                      'sent': ['ble.trust.deny="AA:BB:CC:DD:EE:FF"'], 'after': False, 'pwned': False}


@needs_chrome
def test_trusted_clients_are_listed_with_a_revoke_button_each(tmp_path):
    # 1700000000 is 2023-11-14, 1790000000 is 2026-09-21 (UTC)
    clients = [
        {'id': 'a1', 'name': HOSTILE, 'address': '11:22:33:44:55:66', 'trusted': 1700000000, 'last_connected': None},
        {'id': 'b2', 'name': 'Tablet', 'address': '66:55:44:33:22:11', 'trusted': 1700000000,
         'last_connected': 1790000000},
        {'id': 'c3', 'name': 'Phone', 'address': '', 'trusted': 1700000000, 'last_connected': 1790000000},
    ]
    result = render_page(scenario('''
        serve('pypilot_values', BLE_VALUES);
        serve('pypilot', {'ble.trust.clients': [], 'ble.sessions': []});
        var shown = {empty: $('#ble_no_clients').is(':visible')};
        serve('pypilot', {'ble.trust.clients': CLIENTS, 'ble.sessions': [{'id': 'b2', 'name': 'Tablet'}]});
        shown.empty_after = $('#ble_no_clients').is(':visible');
        shown.rows = $('#ble_clients tbody tr').map(function() {
            return [$(this).children('td').map(function() { return $(this).text(); }).get()];
        }).get();
        shown.images = $('#ble_clients img').length;
        var before = sent().length;
        var asked = [];
        ble_page.confirm = function(question) { asked.push(question); return asked.length > 1; };
        $('#ble_clients tbody tr').eq(0).find('button').click();  // declined
        $('#ble_clients tbody tr').eq(0).find('button').click();  // confirmed
        shown.asked = asked;
        shown.sent = sent().slice(before);
        shown.pwned = !!window.pwned;
        report(shown);
    ''').replace('CLIENTS', json.dumps(clients)).replace('HOSTILE', json.dumps(HOSTILE)), tmp_path)
    rows = result.pop('rows')
    assert [row[:2] for row in rows] == [[HOSTILE, '11:22:33:44:55:66'], ['Tablet', '66:55:44:33:22:11'],
                                         ['Phone', '']]
    assert all('2023' in row[2] for row in rows), rows
    assert [row[3] for row in rows][:2] == ['never', 'connected now']
    assert '2026' in rows[2][3]
    assert all(row[4] == 'Revoke trust' for row in rows)
    assert result == {'empty': True, 'empty_after': False, 'images': 0,
                      'asked': ['Revoke trust for ' + HOSTILE + '?'] * 2,
                      'sent': ['ble.trust.revoke="a1"'], 'pwned': False}


@needs_chrome
def test_page_shows_when_the_pypilot_server_connection_is_lost(tmp_path):
    result = render_page(scenario('''
        serve('pypilot_values', BLE_VALUES);
        var shown = {connected: $('#connection').text()};
        serve('pypilot_disconnect');
        shown.disconnected = $('#connection').text();
        report(shown);
    '''), tmp_path)
    assert result == {'connected': 'Connected', 'disconnected': 'Disconnected'}
