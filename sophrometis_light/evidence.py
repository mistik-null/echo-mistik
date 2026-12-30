"""Exact, single-valued evidence. No fuzzy equivalence, inference, or external truth claims."""
import unicodedata
from collections.abc import Mapping
from types import MappingProxyType
from .contracts import Claim, Decision, Evidence, EvidenceReason, Fact, Relation

MAX_KEY_CHARS = 256
MAX_VALUE_CHARS = 8192
MAX_ALIASES = 256


def key_of(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).split()).casefold()


def value_of(text: str) -> str:
    # Preserve case and punctuation: 'US' and 'us' can mean different things.
    return unicodedata.normalize("NFC", text).strip()


def _valid(text, maximum, multiline=False):
    if not isinstance(text, str) or not text.strip() or len(text) > maximum:
        raise ValueError("Invalid evidence text")
    # Reject unsafe formatting/control/surrogate characters. Preserve ZWNJ/ZWJ used
    # in natural scripts and emoji as exact text, without treating them as aliases. Multiline values may use
    # ordinary newlines and tabs, but keys may not.
    if any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} and
           not (c in "\u200c\u200d" or (multiline and c in "\n\t")) for c in text):
        raise ValueError("Invalid evidence text")
    return text


def validate_key(text):
    key = key_of(_valid(text, MAX_KEY_CHARS))
    if not key or len(key) > MAX_KEY_CHARS:
        raise ValueError("Invalid evidence key")
    return key


def validate_value(text):
    value = value_of(_valid(text, MAX_VALUE_CHARS, multiline=True))
    if not value or len(value) > MAX_VALUE_CHARS:
        raise ValueError("Invalid evidence value")
    return value


class AliasRegistry:
    """Host-provided explicit one-hop aliases. Never learned from a user message or model draft."""
    def __init__(self, aliases=None):
        if aliases is None:
            aliases = {}
        if not isinstance(aliases, Mapping) or len(aliases) > MAX_ALIASES:
            raise ValueError("Invalid alias registry")
        normalized = {}
        for alias, target in aliases.items():
            a, t = validate_key(alias), validate_key(target)
            if a == t or a in normalized:
                raise ValueError("Ambiguous alias")
            normalized[a] = t
        if set(normalized) & set(normalized.values()):
            raise ValueError("Alias chains and cycles are not allowed")
        self._aliases = MappingProxyType(normalized)

    @property
    def aliases(self):
        return self._aliases

    def resolve(self, key):
        key = validate_key(key)
        return self._aliases.get(key, key)


class FactIndex(Mapping):
    """Read-only canonical facts plus explicit aliases and key-only revocations."""
    def __init__(self, facts, revoked, aliases):
        self._facts = MappingProxyType(dict(facts))
        self.revoked = frozenset(revoked)
        self.aliases = aliases

    def __getitem__(self, key):
        return self._facts[key]

    def __iter__(self):
        return iter(self._facts)

    def __len__(self):
        return len(self._facts)

    def resolve(self, key):
        return self.aliases.resolve(key)

    def lookup(self, key):
        return self._facts.get(self.resolve(key))


def index_facts(facts, revoked_keys=(), aliases=None, max_records=10000):
    if type(max_records) is not int or max_records <= 0:
        raise ValueError("Invalid evidence record budget")
    if not isinstance(facts, tuple) and not isinstance(facts, list):
        raise ValueError("Expected bounded fact sequence")
    if not isinstance(revoked_keys, tuple):
        raise ValueError("Expected key-only revocation tuple")
    if len(facts) + len(revoked_keys) > max_records:
        raise ValueError("Snapshot record budget exceeded")
    registry = aliases if isinstance(aliases, AliasRegistry) else AliasRegistry(aliases)
    revoked = {validate_key(key) for key in revoked_keys}
    indexed = {}
    for fact in facts:
        if not isinstance(fact, Fact):
            raise ValueError("Invalid fact")
        key = validate_key(fact.key)
        value = validate_value(fact.value)
        if key in revoked:
            raise ValueError("Active and revoked evidence conflict")
        if key in indexed and validate_value(indexed[key].value) != value:
            raise ValueError("Conflicting snapshot")
        # Identical duplicate records keep the first display label deterministically.
        indexed.setdefault(key, fact)
    if set(registry.aliases) & (set(indexed) | revoked):
        raise ValueError("Alias shadows an actual evidence key")
    return FactIndex(indexed, revoked, registry)


def judge(claim: Claim, indexed: FactIndex) -> Decision:
    if not isinstance(claim, Claim) or not isinstance(claim.relation, Relation):
        raise ValueError("Invalid claim")
    key = indexed.resolve(claim.key)
    candidate = validate_value(claim.value)
    if key in indexed.revoked:
        return Decision(claim, Evidence.UNKNOWN, reason=EvidenceReason.REVOKED)
    fact = indexed.get(key)
    if fact is None:
        return Decision(claim, Evidence.UNKNOWN, reason=EvidenceReason.MISSING)
    matches = validate_value(fact.value) == candidate
    if claim.relation == Relation.NOT_EQUALS:
        state = Evidence.CONTRADICTED if matches else Evidence.SUPPORTED
        reason = EvidenceReason.NEGATED_MATCH if matches else EvidenceReason.NEGATED_MISMATCH
    else:
        state = Evidence.SUPPORTED if matches else Evidence.CONTRADICTED
        reason = EvidenceReason.MATCH if matches else EvidenceReason.MISMATCH
    return Decision(claim, state, fact.value, reason)
