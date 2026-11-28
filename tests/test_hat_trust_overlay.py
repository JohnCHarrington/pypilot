"""
Hat LCD trust code overlay: while a trust request is pending
(`ble.trust.code` set), the LCD shows the trust code and the requester's
name, then returns to the page it covered once the request ends.

The ugfx C extension and its font module are stubbed, so these tests drive
the real `hat/page.py` and `hat/lcd.py` code without a display.
"""
import os
import sys
import types

import pytest

HAT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'hat'))


class FakeSurface:
    def __init__(self, w=64, h=128):
        self.width, self.height = w, h
        self.texts = []

    def box(self, *args):
        pass

    def fill(self, color):
        self.texts = []

    def invert(self, *args):
        pass


class FakeClient:
    def __init__(self):
        self.watches = {}
        self.connection = True

    def watch(self, name, period=True):
        if period is False:
            self.watches.pop(name, None)
        else:
            self.watches[name] = period


@pytest.fixture
def hat(monkeypatch):
    def draw(surface, pos, text, size, bw, crop=False):
        if pos is not False:
            surface.texts.append(text)
        return (len(text) * size // 2, size)

    font = types.ModuleType('font')
    font.draw = draw
    hatpkg = types.ModuleType('pypilot.hat')
    hatpkg.__path__ = []
    ugpkg = types.ModuleType('pypilot.hat.ugfx')
    ugpkg.__path__ = []
    ugpkg.ugfx = types.ModuleType('pypilot.hat.ugfx.ugfx')
    for name, mod in (('font', font), ('pypilot.hat', hatpkg),
                      ('pypilot.hat.ugfx', ugpkg), ('pypilot.hat.ugfx.ugfx', ugpkg.ugfx)):
        monkeypatch.setitem(sys.modules, name, mod)
    for name in ('page', 'lcd', 'menu'):
        monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.syspath_prepend(HAT_DIR)
    import lcd
    import page
    yield types.SimpleNamespace(page=page, lcd=lcd)
    for name in ('page', 'lcd', 'menu'):
        sys.modules.pop(name, None)


def make_lcd(hat, page_factory=None):
    """An LCD with the attributes poll-step code uses, without a screen."""
    lcd = hat.lcd.LCD.__new__(hat.lcd.LCD)
    lcd.surface = FakeSurface()
    lcd.bw = 1
    lcd.last_msg = {}
    lcd.client = FakeClient()
    lcd.keypad = hat.lcd.Key()
    lcd.buzz_key = lambda: None
    lcd.receive = lambda: None
    lcd.menu = None
    lcd.trust_dismissed = None
    base = hat.page.page('base')
    base.lcd = lcd
    base.prev = None
    base.process = lambda: None
    lcd.page = base
    return lcd


def pending(lcd, code='123456', name='Skipper phone'):
    lcd.last_msg['ble.trust.code'] = code
    lcd.last_msg['ble.trust.request'] = {'name': name, 'address': 'AA:BB:CC:DD:EE:FF',
                                         'expires': 2000000000}


def ended(lcd):
    lcd.last_msg['ble.trust.code'] = ''
    lcd.last_msg['ble.trust.request'] = ''


def test_trust_values_stay_watched_whatever_the_page(hat):
    lcd = make_lcd(hat)
    lcd.page.watches = {'ap.heading': 1}
    lcd.update_watches()
    assert 'ble.trust.code' in lcd.client.watches
    assert 'ble.trust.request' in lcd.client.watches
    assert 'ap.heading' in lcd.client.watches
    lcd.page.watches = {}
    lcd.update_watches()
    assert 'ble.trust.code' in lcd.client.watches
    assert 'ap.heading' not in lcd.client.watches


def test_overlay_shows_code_and_requester_name_while_request_pending(hat):
    lcd = make_lcd(hat)
    base = lcd.page
    pending(lcd)
    lcd.step()
    assert isinstance(lcd.page, hat.page.trustcode)
    assert lcd.page.prev is base
    lcd.page.display(True)
    assert '123456' in lcd.surface.texts
    assert any('Skipper phone' in t for t in lcd.surface.texts)
    assert 'type code on device' in [' '.join(t.split()) for t in lcd.surface.texts]  # typed, not compared


@pytest.mark.parametrize('end', ['empty', 'missing', 'disconnected'])
def test_overlay_dismissed_when_request_ends(hat, end):
    lcd = make_lcd(hat)
    base = lcd.page
    pending(lcd)
    lcd.step()
    if end == 'empty':
        ended(lcd)
    elif end == 'missing':
        lcd.last_msg = {}
    else:
        lcd.client.connection = False
    lcd.need_refresh = False
    lcd.step()
    assert lcd.page is base
    assert lcd.need_refresh


def test_a_new_trust_code_replaces_the_old_one(hat):
    lcd = make_lcd(hat)
    base = lcd.page
    pending(lcd, '111111')
    lcd.step()
    pending(lcd, '222222')
    lcd.step()
    lcd.step()
    assert isinstance(lcd.page, hat.page.trustcode)
    assert lcd.page.prev is base
    lcd.page.display(True)
    assert '222222' in lcd.surface.texts


def test_no_overlay_when_ble_off_or_missing(hat):
    lcd = make_lcd(hat)
    base = lcd.page
    lcd.step()
    assert lcd.page is base
    ended(lcd)
    lcd.step()
    assert lcd.page is base


def test_malformed_code_is_not_shown(hat):
    lcd = make_lcd(hat)
    base = lcd.page
    for bad in ('12345', 'abcdef', 123456, {'code': 1}, None):
        lcd.last_msg['ble.trust.code'] = bad
        lcd.step()
        assert lcd.page is base


def test_mode_key_hides_overlay_locally_until_next_code(hat):
    lcd = make_lcd(hat)
    base = lcd.page
    pending(lcd, '111111')
    lcd.step()
    lcd.keypad.update(hat.page.MODE, True)
    lcd.step()
    assert lcd.page is base
    lcd.step()
    assert lcd.page is base  # still hidden for the same code
    pending(lcd, '222222')
    lcd.step()
    assert isinstance(lcd.page, hat.page.trustcode)


def test_steering_keys_do_not_dismiss_overlay(hat):
    lcd = make_lcd(hat)
    pending(lcd)
    lcd.step()
    overlay = lcd.page
    lcd.keypad.update(hat.page.BIG_PORT, True)
    lcd.step()
    assert lcd.page is overlay


@pytest.mark.parametrize('raw, shown', [
    ('Skipper phone', 'Skipper phone'),
    ('evil\x1b[2J\nname\x00', 'evil[2Jname'),
    ('café', 'caf?'),
    ('A' * 40, 'A' * 16),
    (None, ''),
    (42, ''),
])
def test_requester_name_is_rendered_safely(hat, raw, shown):
    assert hat.page.trust_display_name(raw) == shown


def test_overlay_copes_with_missing_or_odd_request(hat):
    lcd = make_lcd(hat)
    lcd.last_msg['ble.trust.code'] = '654321'
    for request in (None, '', 'x', {'name': '☃' * 32}):
        lcd.last_msg['ble.trust.request'] = request
        lcd.step()
        lcd.page.display(True)
        assert '654321' in lcd.surface.texts
