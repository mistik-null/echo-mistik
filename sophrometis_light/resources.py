"""Monotonic cooperative deadline and conservative reservation ledger."""
import time
from dataclasses import dataclass


class DeadlineExceeded(RuntimeError):
    pass


class ResourceExhausted(RuntimeError):
    pass


@dataclass(frozen=True)
class ResourceReport:
    calls_reserved: int = 0
    completion_tokens_reserved: int = 0
    input_bytes_reserved: int = 0
    elapsed_ms: int = 0
    deadline_exceeded: bool = False


class RequestBudget:
    """Per request; allocations reserved before calls, never refunded on failure."""
    def __init__(self, limits, clock=time.monotonic):
        self.limits = limits
        self.clock = clock
        self.start = clock()
        self.end = self.start + limits.total_timeout_seconds
        self.calls = self.tokens = self.input_bytes = 0

    def remaining(self):
        return max(0.0, self.end - self.clock())

    def check(self):
        if self.remaining() <= 0:
            raise DeadlineExceeded("Request deadline exceeded")

    def admit_input(self, byte_count):
        self.check()
        if type(byte_count) is not int or byte_count < 0 or self.input_bytes + byte_count > self.limits.total_input_bytes:
            raise ResourceExhausted("Input byte budget exhausted")
        self.input_bytes += byte_count

    def reserve(self, requested_tokens, timeout, input_bytes=0):
        self.check()
        if type(requested_tokens) is not int or requested_tokens < 1:
            raise ValueError("Invalid completion budget")
        if self.calls >= self.limits.remote_calls or self.tokens >= self.limits.total_completion_tokens:
            raise ResourceExhausted("Remote call or completion budget exhausted")
        allowed = min(requested_tokens, self.limits.total_completion_tokens - self.tokens)
        self.admit_input(input_bytes)
        self.calls += 1
        self.tokens += allowed
        remaining = self.remaining()
        if remaining <= 0:
            raise DeadlineExceeded("Request deadline exceeded")
        return allowed, min(timeout, remaining)

    def report(self):
        return ResourceReport(self.calls, self.tokens, self.input_bytes,
                              max(0, int((self.clock() - self.start) * 1000)), self.remaining() <= 0)
