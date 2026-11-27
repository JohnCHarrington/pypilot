"""
A real pypilot server running in the test process, for tests that need the
actual protocol: ownership, read-only enforcement, persistence, watches.

Use the `real_server` fixture (tests/conftest.py):

    def test_x(real_server):
        owner = real_server.pipe_client()      # before start(); may register values
        owner.register(Property('x.y', 1))
        real_server.start()
        tcp = real_server.tcp_client()          # a LAN client, cannot register
        tcp.watch('x.y')
        got = {}
        real_server.pump(lambda: 'x.y' in got, owner.poll, lambda: got.update(tcp.receive(.01)))

The server runs with multiprocessing on (real os pipes, so pipe clients have
pollable fds) but is polled by a daemon thread here instead of a forked
process. The config directory (PYPILOT_CONFIG_DIR), HOME and the port are
all per test; zeroconf is disabled because it starts a non-daemon thread
that would keep pytest from exiting.

Send structured or untrusted data as JSON (`RawClient.set`, or
`name=json.dumps(v)` via `client.send`): `pypilotClient.set` does not escape strings.
"""
import json
import socket
import threading
import time
from types import SimpleNamespace

import client as pypilot_client
import server as pypilot_server


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return port


class RealServer:
    def __init__(self, tmp_path, monkeypatch):
        self.config_dir = str(tmp_path) + '/'
        self.port = free_port()
        monkeypatch.setenv('PYPILOT_CONFIG_DIR', self.config_dir)
        monkeypatch.setenv('HOME', str(tmp_path))  # TCP pypilotClient writes ~/.pypilot
        monkeypatch.setattr(pypilot_server, 'configfilepath', self.config_dir)
        monkeypatch.setattr(pypilot_server, 'DEFAULT_PORT', self.port)
        monkeypatch.setattr(pypilot_server, 'zeroconf', lambda: SimpleNamespace(start=lambda: None))
        self.server = pypilot_server.pypilotServer()
        self.server.multiprocessing = True
        self.stop = threading.Event()
        self.thread = None
        self.sockets = []
        self.pipe_clients = []

    def write_config(self, values):
        '''store persistent values as if from an earlier run; call before start()'''
        with open(self.config_dir + pypilot_server.configfilename, 'w') as f:
            for name, value in values.items():
                f.write(name + '=' + json.dumps(value) + '\n')

    def pipe_client(self):
        '''a pipe client (like the autopilot's or a bridge's); call before start()'''
        c = pypilot_client.pypilotClient(self.server)
        self.pipe_clients.append(c)
        return c

    def start(self):
        self.server.init()

        def run():
            while not self.stop.is_set():
                self.server.poll(.01)

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def tcp_client(self):
        '''a pypilotClient connected over TCP, as LAN clients are'''
        c = pypilot_client.pypilotClient('127.0.0.1')
        c.config['port'] = self.port
        return c

    def raw_client(self):
        '''a RawClient: a plain TCP connection, for exact protocol lines'''
        s = socket.create_connection(('127.0.0.1', self.port))
        s.settimeout(0)
        self.sockets.append(s)
        return RawClient(s)

    def pump(self, until, *pollers, timeout=5):
        '''call each poller repeatedly until until() is true; fail after timeout seconds'''
        deadline = time.monotonic() + timeout
        while True:
            for poll in pollers:
                poll()
            if until():
                return
            if time.monotonic() > deadline:
                raise AssertionError('timed out waiting for condition')
            time.sleep(.005)

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join(2)
        for s in self.sockets:
            s.close()
        if self.server.initialized:
            for s in self.server.sockets:
                s.close()
            self.server.server_socket.close()
            self.server.initialized = False  # __del__ would store and close again
        for pipe in self.server.pipes:
            pipe.close()
        for c in self.pipe_clients:
            c.connection.close()



class RawClient:
    '''a plain TCP connection to the server that records every line it gets

    values: the latest value of each name (JSON decoded); errors: error= texts;
    lines: every line in order. Call receive() (non-blocking) to read more.
    '''

    def __init__(self, sock):
        self.sock = sock
        self.buf = b''
        self.lines = []
        self.values = {}
        self.errors = []

    def send(self, *lines):
        self.sock.sendall(''.join(line + '\n' for line in lines).encode())

    def set(self, name, value):
        self.send(name + '=' + json.dumps(value))

    def watch(self, *names):
        self.send('watch=' + json.dumps({name: True for name in names}))

    def receive(self):
        try:
            data = self.sock.recv(65536)
        except BlockingIOError:
            return
        *lines, self.buf = (self.buf + data).split(b'\n')
        for line in lines:
            line = line.decode()
            self.lines.append(line)
            name, data = line.split('=', 1)
            if name == 'error':
                self.errors.append(data)
            else:
                self.values[name] = json.loads(data)
