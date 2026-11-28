"""
Shared pytest fixtures for the pypilot test suite.

pypilot's modules import sibling modules by bare name (`import values`,
`from client import ...`), so this conftest prepends the `pypilot/`
source directory to `sys.path` before any test module imports them.

Many modules also call `_()` from gettext, which is normally installed
as a builtin by `pypilot/gettext_loader.py`. For test purposes we install
an identity function so modules can import even when no locale data is
available.
"""
import builtins
import os
import sys
import types

import pytest

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
_PKG_DIR = os.path.join(_REPO_ROOT, 'pypilot')

# Both the repo root (for `import pypilot.*`) and the inner pypilot
# directory (for bare `import values`, `from nmea import ...` used
# throughout the source) need to be on the path.
for p in (_REPO_ROOT, _PKG_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

# Install a no-op `_` so modules that depend on gettext_loader can import
# without the locale data being compiled.
if not hasattr(builtins, '_'):
    builtins._ = lambda s: s

# pypilot.linebuffer.linebuffer is a C extension that is only built
# during `pip install`. If it is not importable, install a pure-Python
# replacement with the same interface (see linebuffer/linebuffer.h) so that
# modules which import it (nonblockingpipe, bufferedsocket) work, including
# real socket and os-pipe I/O for tests that run an in-process server.
try:
    from pypilot.linebuffer import linebuffer as _real_linebuffer  # noqa: F401
except Exception:
    linebuffer_shim = types.ModuleType('pypilot.linebuffer.linebuffer')

    class _LineBuffer:
        def __init__(self, fd):
            self.fd = fd
            self.buf = b''

        def recv(self):
            '''read what is available; True if anything was read'''
            try:
                data = os.read(self.fd, 65536)
            except (BlockingIOError, InterruptedError):
                return False
            if not data:
                return False
            self.buf += data
            return True

        def line(self):
            '''the next complete line including its newline, or None'''
            i = self.buf.find(b'\n')
            if i < 0:
                return None
            line, self.buf = self.buf[:i + 1], self.buf[i + 1:]
            return line.decode()

        readline_nmea = line

    linebuffer_shim.LineBuffer = _LineBuffer
    # Keep the real pypilot package; only register the submodule shims.
    pkg_shim = sys.modules.get('pypilot.linebuffer')
    if pkg_shim is None:
        pkg_shim = types.ModuleType('pypilot.linebuffer')
        pkg_shim.__path__ = [os.path.join(_PKG_DIR, 'linebuffer')]
    pkg_shim.linebuffer = linebuffer_shim
    sys.modules['pypilot.linebuffer'] = pkg_shim
    sys.modules['pypilot.linebuffer.linebuffer'] = linebuffer_shim


@pytest.fixture
def real_server(tmp_path, monkeypatch):
    '''a real pypilot server running in-process; see tests/realserver.py'''
    from realserver import RealServer
    server = RealServer(tmp_path, monkeypatch)
    yield server
    server.close()


@pytest.fixture
def pilot(real_server):
    '''the BLE bridge on the in-memory link to a real server, trusting ble_helpers.KEY'''
    from ble_helpers import KEY, Pilot
    return Pilot(real_server, trusted=[KEY])
