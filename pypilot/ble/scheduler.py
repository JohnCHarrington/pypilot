"""The outgoing scheduler: latest value wins on the pilot -> client direction.

A session reads its server connection as fast as the server sends and pushes
every line here; it pops lines whenever the link can take more. When a client
watches more than the link can carry, pending values are merged so the client
gets each value's latest line, fairly, instead of falling behind (spec #3,
Bandwidth).

  conflatable  `name=value` lines for a value: a map from name to the latest
               line, so a newer line replaces a pending older one in place
  ordered      `values=` (incremental, so it can't be merged), `error=` and any
               line that isn't a value: a FIFO, always sent first

Of the pending names, the one that has gone longest without being sent goes
next, so small values are never starved by large ones. "Longest" is kept as
the order of sending (a counter) rather than clock readings: several lines
often go in one poll, and equal clock readings would tie.

The ordered FIFO is capped at ORDERED_CAP bytes; going over it raises the
overload alert, which ends the session. The map is naturally limited by the
number of values.

LatestValueQueue meets the session's outgoing-queue contract:
push(line), pop() -> line or None, len().
"""
import collections

from .record import OVERLOAD, Alert

ORDERED_CAP = 64 * 1024
ORDERED_NAMES = (b'values', b'error')


def conflatable_name(line):
    '''the value name of a `name=value` line, or None for an ordered line'''
    name, sep, _ = line.partition(b'=')
    if not sep or not name or name in ORDERED_NAMES:
        return None
    return name


class LatestValueQueue:
    def __init__(self, ordered_cap=ORDERED_CAP):
        self.ordered_cap = ordered_cap
        self.ordered = collections.deque()
        self.ordered_size = 0
        self.pending = {}  # name -> latest line; dicts keep a replaced key in place
        self.last_sent = {}  # name -> sends count when its line was last popped
        self.sends = 0

    def push(self, line):
        name = conflatable_name(line)
        if name is not None:
            self.pending[name] = line
            return
        if self.ordered_size + len(line) > self.ordered_cap:
            raise Alert(OVERLOAD, f'more than {self.ordered_cap} bytes of ordered lines queued')
        self.ordered.append(line)
        self.ordered_size += len(line)

    def pop(self):
        if self.ordered:
            line = self.ordered.popleft()
            self.ordered_size -= len(line)
            return line
        if not self.pending:
            return None
        name = min(self.pending, key=lambda n: self.last_sent.get(n, -1))
        self.sends += 1
        self.last_sent[name] = self.sends
        return self.pending.pop(name)

    def __len__(self):
        return len(self.ordered) + len(self.pending)
