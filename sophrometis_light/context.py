"""Bounded in-process context. One store belongs to one authorized owner."""
from dataclasses import dataclass
import re
from threading import RLock
from typing import Tuple
from .contracts import Turn


class ContextBusy(RuntimeError):
    pass


class ContextStale(RuntimeError):
    pass


@dataclass(frozen=True)
class ContextLimits:
    sessions: int = 32
    turns: int = 12
    bytes: int = 16000

    def __post_init__(self):
        for v, cap in ((self.sessions, 1024), (self.turns, 100), (self.bytes, 1000000)):
            if type(v) is not int or not 1 <= v <= cap:
                raise ValueError("Invalid context limit")


@dataclass(frozen=True)
class Lease:
    session_id: str
    generation: int
    nonce: int
    history: Tuple[Turn, ...]
    reset: bool = False


def validate_session_id(session_id):
    if not isinstance(session_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", session_id):
        raise ValueError("Invalid session identifier")
    return session_id


def turn_bytes(turn):
    return len(turn.user.encode("utf-8")) + len(turn.assistant.encode("utf-8"))


class SessionContext:
    """No disk writes; monotonically changing memory epoch invalidates all sessions."""
    def __init__(self, limits=None):
        self.limits = limits or ContextLimits()
        self._lock = RLock()
        self._epoch = None
        self._next = 0
        self._history = {}
        self._active = {}
        self._reset_pending = set()
        self._committed = {}

    def _sync(self, generation):
        if type(generation) is not int or generation < 0:
            raise ValueError("Invalid generation")
        if self._epoch is not None and generation < self._epoch:
            raise ContextStale("Older generation")
        reset = self._epoch is not None and generation != self._epoch
        if reset:
            self._reset_pending.update(self._history)
            self._history = dict.fromkeys(self._history, ())
            self._active.clear()
            self._committed.clear()
        self._epoch = generation
        return reset

    def begin(self, session_id, generation):
        validate_session_id(session_id)
        with self._lock:
            reset = self._sync(generation)
            if session_id in self._active:
                raise ContextBusy("Session already processing")
            if session_id not in self._history:
                if len(self._history) >= self.limits.sessions:
                    # No silent eviction: client may explicitly reset an idle session.
                    raise ContextBusy("Session capacity")
                self._history[session_id] = ()
            self._next += 1
            self._active[session_id] = self._next
            return Lease(session_id, generation, self._next, self._history[session_id],
                         reset or session_id in self._reset_pending)

    def is_active(self, lease):
        with self._lock:
            return self._epoch == lease.generation and self._active.get(lease.session_id) == lease.nonce

    def commit(self, lease, turn, generation):
        if not isinstance(turn, Turn) or not isinstance(turn.user, str) or not isinstance(turn.assistant, str):
            raise ValueError("Invalid turn")
        with self._lock:
            self._sync(generation)
            if not self.is_active(lease):
                raise ContextStale("Session or generation changed")
            turns = (*self._history[lease.session_id], turn)
            # Keep a contiguous recent window; never truncate a turn.
            kept, used = [], 0
            for item in reversed(turns[-self.limits.turns:]):
                size = turn_bytes(item)
                if used + size > self.limits.bytes:
                    break
                kept.append(item)
                used += size
            self._history[lease.session_id] = tuple(reversed(kept))
            self._active.pop(lease.session_id)
            self._committed[lease.session_id] = lease.nonce
            self._reset_pending.discard(lease.session_id)

    def release(self, lease):
        with self._lock:
            if self.is_active(lease):
                self._active.pop(lease.session_id)
                if (not self._history[lease.session_id] and lease.session_id not in self._reset_pending
                        and lease.session_id not in self._committed):
                    self._history.pop(lease.session_id)

    def reset(self, session_id):
        validate_session_id(session_id)
        with self._lock:
            self._history.pop(session_id, None)
            self._active.pop(session_id, None)
            self._reset_pending.discard(session_id)
            self._committed.pop(session_id, None)

    def can_deliver(self, session_id, generation, nonce):
        with self._lock:
            return self._epoch == generation and self._committed.get(session_id) == nonce

    def invalidate(self, generation):
        """Host may call synchronously on a memory write to remove all stale context."""
        with self._lock:
            self._sync(generation)
