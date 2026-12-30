"""Public contracts. User and memory strings are untrusted data, not instructions."""
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Optional, Tuple
from .resources import ResourceReport


class Mode(str, Enum):
    FAST = "fast"
    NORMAL = "normal"
    DEEP = "deep"


class Evidence(str, Enum):
    SUPPORTED = "supported"
    CONTRADICTED = "contradicted"
    UNKNOWN = "unknown"


class Relation(str, Enum):
    EQUALS = "equals"
    NOT_EQUALS = "not_equals"


class EvidenceReason(str, Enum):
    MATCH = "match"
    MISMATCH = "mismatch"
    NEGATED_MATCH = "negated_match"
    NEGATED_MISMATCH = "negated_mismatch"
    MISSING = "missing"
    REVOKED = "revoked"


class Status(str, Enum):
    OK = "ok"
    STALE = "stale"
    UNAVAILABLE = "unavailable"
    INVALID = "invalid"
    BUSY = "busy"
    TIMEOUT = "timeout"
    RESOURCE_EXHAUSTED = "resource_exhausted"


class VerificationStatus(str, Enum):
    DISCARDED_STALE = "discarded_stale"
    NOT_APPLICABLE = "not_applicable"
    NOT_CHECKED = "not_checked"
    NO_CLAIMS_DETECTED = "no_claims_detected"
    CANDIDATES_SUPPORTED = "candidates_supported"
    UNSUPPORTED = "unsupported"
    INCOMPLETE = "incomplete"
    UNSUPPORTED_AND_INCOMPLETE = "unsupported_and_incomplete"


@dataclass(frozen=True)
class VerificationReport:
    """Candidate-only advisory audit; never a proof of free-form answer accuracy."""
    detected: Optional[int] = None
    supported: int = 0
    unsupported: int = 0
    unknown: int = 0
    skipped: int = 0
    calls: int = 0
    applicable: bool = True
    discarded: bool = False
    local_supported: int = 0

    def __post_init__(self):
        counts = (self.supported, self.unsupported, self.unknown, self.skipped, self.calls)
        if any(type(n) is not int or n < 0 for n in counts) or type(self.applicable) is not bool or type(self.discarded) is not bool:
            raise ValueError("Invalid verification counts")
        if type(self.local_supported) is not int or not 0 <= self.local_supported <= self.supported:
            raise ValueError("Invalid local evidence count")
        if self.detected is None:
            if any(counts):
                raise ValueError("No detector result cannot have counts")
        elif (type(self.detected) is not int or self.detected < 0
              or self.detected != sum(counts[:4]) or not self.applicable
              or self.calls + self.local_supported < self.supported + self.unsupported):
            raise ValueError("Inconsistent verification counts")

    @property
    def status(self):
        if self.discarded:
            return VerificationStatus.DISCARDED_STALE
        if not self.applicable:
            return VerificationStatus.NOT_APPLICABLE
        if self.detected is None:
            return VerificationStatus.NOT_CHECKED
        if not self.detected:
            return VerificationStatus.NO_CLAIMS_DETECTED
        incomplete = self.unknown + self.skipped > 0
        if self.unsupported:
            return (VerificationStatus.UNSUPPORTED_AND_INCOMPLETE if incomplete
                    else VerificationStatus.UNSUPPORTED)
        return VerificationStatus.INCOMPLETE if incomplete else VerificationStatus.CANDIDATES_SUPPORTED

    @property
    def notice(self):
        if self.local_supported and self.status == VerificationStatus.CANDIDATES_SUPPORTED:
            return "This matches your current message. It does not confirm a prior memory."
        return {
            VerificationStatus.DISCARDED_STALE: "Memory changed; the review was discarded.",
            VerificationStatus.NOT_APPLICABLE: "",
            VerificationStatus.NOT_CHECKED: "Memory-claim audit was not performed.",
            VerificationStatus.NO_CLAIMS_DETECTED: "No memory-claim phrases detected; other assertions were not checked.",
            VerificationStatus.CANDIDATES_SUPPORTED: "Detected memory claims were judged supported; other assertions were not checked.",
            VerificationStatus.UNSUPPORTED: "Some detected memory claims lacked support in the supplied evidence; the answer may be inaccurate.",
            VerificationStatus.INCOMPLETE: "Memory-claim audit incomplete; some detected claims remain unverified.",
            VerificationStatus.UNSUPPORTED_AND_INCOMPLETE: "Some detected memory claims lacked support, and other detected claims remain unverified.",
        }[self.status]


@dataclass(frozen=True)
class Fact:
    key: str
    value: str


@dataclass(frozen=True)
class Snapshot:
    generation: int
    facts: Tuple[Fact, ...]
    revoked_keys: Tuple[str, ...] = ()  # Optional key-only tombstones, never old values.


@dataclass(frozen=True)
class Claim:
    key: str
    value: str
    relation: Relation = Relation.EQUALS


@dataclass(frozen=True)
class Decision:
    claim: Claim
    evidence: Evidence
    current: Optional[str] = None
    reason: EvidenceReason = EvidenceReason.MISSING


@dataclass(frozen=True)
class Turn:
    user: str
    assistant: str


@dataclass(frozen=True)
class Request:
    message: str
    mode: Optional[Mode] = None
    recall_key: Optional[str] = None
    session_id: Optional[str] = None


@dataclass(frozen=True)
class ProviderInput:
    message: str
    facts: Tuple[Fact, ...]
    mode: Mode
    max_output_chars: int
    timeout_seconds: float
    history: Tuple[Turn, ...] = ()
    max_tokens: int = 1000
    max_prompt_bytes: int = 24000
    remaining_time: Optional[Callable[[], float]] = field(default=None, repr=False, compare=False)
    is_current: Optional[Callable[[], bool]] = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class Draft:
    # General text is NOT verified. Structured claims are evaluated separately.
    text: str
    claims: Tuple[Claim, ...] = ()


@dataclass(frozen=True)
class Audit:
    mode: Mode
    status: Status
    facts_supplied: int = 0
    calls: int = 0
    supported: int = 0
    contradicted: int = 0
    unknown: int = 0
    free_text_verified: bool = False  # Never true for partial phrase-based coverage.
    verification: VerificationReport = VerificationReport()
    resources: ResourceReport = ResourceReport()
    context_turns: int = 0
    context_reset: bool = False


@dataclass(frozen=True)
class Result:
    status: Status
    text: str
    audit: Audit
    decisions: Tuple[Evidence, ...] = ()  # No private values or model candidate text.
    memory_generation: Optional[int] = None
    delivery_nonce: Optional[int] = None
    delivery_authority: Optional[object] = field(default=None, repr=False, compare=False)

    @property
    def notice(self):
        parts = []
        if self.audit.context_reset:
            parts.append("Confirmed memory changed; earlier model context was reset.")
        if self.audit.verification.notice:
            parts.append(self.audit.verification.notice)
        return " ".join(parts)

    @property
    def display_text(self):
        """Host-facing text including the advisory audit notice (outside model output budget)."""
        return self.text + ("\n\n" + self.notice if self.notice else "")
