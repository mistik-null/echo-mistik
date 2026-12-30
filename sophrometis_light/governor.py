"""Fixed per-request limits; provider must enforce its own transport timeout."""
from dataclasses import dataclass
import re
from .contracts import Mode, Request
from .evidence import key_of


@dataclass(frozen=True)
class Limits:
    input_chars: int = 8000
    output_chars: int = 4000
    fact_chars: int = 2000
    fact_count: int = 12
    claims: int = 20
    snapshot_records: int = 10000
    timeout_seconds: float = 15.0
    total_timeout_seconds: float = 45.0
    remote_calls: int = 5
    generation_tokens: int = 1000
    total_completion_tokens: int = 5000
    total_input_bytes: int = 64000
    generation_input_bytes: int = 24000

    def __post_init__(self):
        for v in (self.input_chars, self.output_chars, self.fact_chars, self.fact_count, self.claims, self.snapshot_records, self.remote_calls, self.generation_tokens,
                  self.total_completion_tokens, self.total_input_bytes, self.generation_input_bytes):
            if type(v) is not int or v < 1:
                raise ValueError("Limits must be positive integers")
        if not 0 < self.total_timeout_seconds <= 180:
            raise ValueError("Invalid total timeout")
        if not 0 < self.timeout_seconds <= 120:
            raise ValueError("Invalid timeout")


def route(request: Request) -> Mode:
    if request.recall_key is not None:
        return Mode.FAST
    if request.mode is not None:
        return Mode(request.mode)
    words = set(re.findall(r"\w+", request.message.casefold()))
    if len(words) >= 70 or words & {"audit", "compare", "analyze", "analyse", "debug"}:
        return Mode.DEEP
    if words and words <= {"hello", "hi", "hey", "thanks", "thank", "you", "bye"}:
        return Mode.FAST
    return Mode.NORMAL


def select_facts(message, indexed, limits, hints=None):
    # Default privacy policy: supply only matching keyed facts, never fill with unrelated facts.
    message_tokens = re.findall(r"\w+", key_of(message))
    words = set(message_tokens)
    stop = {"my", "the", "a", "an", "is", "are", "what", "do", "i", "me", "you", "of", "and", "for", "to", "in"}
    words -= stop
    # Match explicit alias token sequences, not arbitrary substrings or inferred synonyms.
    alias_targets = set(hints(message, indexed)) if hints else set()
    for alias, target in indexed.aliases.aliases.items():
        terms = re.findall(r"\w+", alias)
        if terms and any(message_tokens[i:i + len(terms)] == terms
                         for i in range(len(message_tokens) - len(terms) + 1)):
            alias_targets.add(target)
    scored = []
    for key, fact in indexed.items():
        score = len(words & (set(re.findall(r"\w+", key)) - stop))
        if key in alias_targets:
            score += 100
        if score:
            scored.append((-score, key, fact))
    result, used = [], 0
    for _, _, fact in sorted(scored, key=lambda row: row[:2]):
        cost = len(fact.key) + len(fact.value)
        if used + cost <= limits.fact_chars and len(result) < limits.fact_count:
            result.append(fact)
            used += cost
    return tuple(result)
