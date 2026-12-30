"""Structural adapter for Echo's MnemaLight; imports no private or public Echo code."""
from ..contracts import Fact, Snapshot


class InconsistentSnapshot(RuntimeError):
    pass


class MnemaReadAdapter:
    """Requires generation() and entries(); never invokes change(), clear() or stage()."""
    def __init__(self, store):
        self._store = store

    def generation(self):
        value = self._store.generation()
        if type(value) is not int or value < 0:
            raise ValueError("Invalid generation")
        return value

    def snapshot(self):
        before = self.generation()
        rows = self._store.entries()
        # A None value is a tombstone; it must never reach the provider.
        facts, revoked = [], []
        for row in rows:
            if row["value"] is None:
                revoked.append(row["label"])
            else:
                facts.append(Fact(row["label"], row["value"]))
        after = self.generation()
        if before != after:
            raise InconsistentSnapshot("Memory changed during read")
        return Snapshot(before, tuple(facts), tuple(revoked))
