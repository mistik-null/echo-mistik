"""Optional adapter for public Mistikguard 0.1.2; no third-party code bundled."""
import logging
import json
from types import SimpleNamespace
from dataclasses import dataclass
from ..contracts import VerificationReport


@dataclass(frozen=True)
class GuardLimits:
    candidates: int = 2
    calls: int = 4
    max_tokens: int = 1000
    timeout_seconds: float = 6.0

    def __post_init__(self):
        for value, maximum in ((self.candidates, 8), (self.calls, 16), (self.max_tokens, 4096)):
            if type(value) is not int or not 1 <= value <= maximum:
                raise ValueError("Invalid guard budget")
        if not 0 < self.timeout_seconds <= 30:
            raise ValueError("Invalid guard timeout")


class _BudgetClient:
    """Count underlying create attempts, including upstream's retry. SDK retries disabled."""
    def __init__(self, client, limits, is_current, budget=None):
        self.client = client
        self.limits = limits
        self.is_current = is_current
        self.budget = budget
        self.calls = 0
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        if self.calls >= self.limits.calls or not self.is_current():
            raise RuntimeError("Judge budget or generation no longer valid")
        if not logging.getLogger("mistikguard").disabled:
            raise RuntimeError("Upstream content logging must remain disabled")
        # Require the OpenAI client with_options contract. No unbounded fallback.
        requested = min(kwargs.get("max_tokens", self.limits.max_tokens), self.limits.max_tokens)
        timeout = self.limits.timeout_seconds
        if self.budget is not None:
            size = len(json.dumps(kwargs.get("messages", []), ensure_ascii=False).encode("utf-8"))
            requested, timeout = self.budget.reserve(requested, timeout, size)
        client = self.client.with_options(max_retries=0, timeout=timeout)
        kwargs["max_tokens"] = requested
        if not self.is_current():
            raise RuntimeError("Generation no longer valid")
        if self.budget is not None:
            self.budget.check()
        self.calls += 1
        return client.chat.completions.create(**kwargs)


class MistikguardVerifier:
    """Use detect_memory_claims and judge_claim_detailed, NOT the overlap shortcut.

    Remote judging is opt-in by supplying a client/model. Only facts already
    selected for the generation call are forwarded. Current message forwarding
    is separately opt-in. The host must display Result.notice.
    """
    def __init__(self, client=None, model=None, limits=None, include_current_message=False,
                 detector=None, detailed_judge=None):
        if (client is None) != (model is None):
            raise ValueError("Provide both client and model, or neither")
        if model is not None and (not isinstance(model, str) or not model.strip()):
            raise ValueError("Invalid judge model")
        if client is not None and not callable(getattr(client, "with_options", None)):
            raise ValueError("Judge client must support bounded with_options")
        if type(include_current_message) is not bool:
            raise ValueError("Explicit current-message opt-in required")
        self.client, self.model = client, model
        self.limits = limits or GuardLimits()
        self.include_current_message = include_current_message
        self.detector, self.detailed_judge = detector, detailed_judge
        # Public 0.1.2 logs raw claim text/reasons and errors. Explicit integration
        # disables its named logger process-wide; do not re-enable it.
        logging.getLogger("mistikguard").disabled = True

    def verify(self, text, facts, message, is_current):
        return self.verify_with_budget(text, facts, message, is_current, None)

    def verify_with_budget(self, text, facts, message, is_current, budget):
        if not text.strip():
            return VerificationReport(applicable=False)
        if not is_current() or not logging.getLogger("mistikguard").disabled:
            return VerificationReport()
        try:
            detector = self.detector
            if detector is None:
                from mistikguard.memory_audit import detect_memory_claims
                detector = detect_memory_claims
            candidates = detector(text)
            if not isinstance(candidates, list):
                raise ValueError("Unexpected detector result")
            for item in candidates:
                if (not isinstance(item, tuple) or len(item) != 2 or
                        not all(isinstance(part, str) and part.strip() for part in item)
                        or item[1] not in text):
                    raise ValueError("Invalid detector candidate")
        except Exception:
            return VerificationReport()
        count = len(candidates)
        if not count:
            return VerificationReport(detected=0)
        if self.client is None:
            return VerificationReport(detected=count, skipped=count)
        try:
            detailed_judge = self.detailed_judge
            if detailed_judge is None:
                from mistikguard.audit_judge import judge_claim_detailed
                detailed_judge = judge_claim_detailed
        except Exception:
            return VerificationReport(detected=count, skipped=count)

        bounded = _BudgetClient(self.client, self.limits, is_current, budget)
        memory_texts = [f"{f.key} = {f.value}" for f in facts]
        recent = [message] if self.include_current_message else []
        supported = unsupported = unknown = skipped = 0
        for i, (_, sentence) in enumerate(candidates):
            if (i >= self.limits.candidates or bounded.calls >= self.limits.calls or
                    not is_current() or not logging.getLogger("mistikguard").disabled or
                    (budget is not None and (budget.remaining() <= 0 or budget.calls >= budget.limits.remote_calls
                                             or budget.tokens >= budget.limits.total_completion_tokens))):
                skipped += count - i
                break
            before = bounded.calls
            try:
                verdict = detailed_judge(bounded, self.model, sentence, list(memory_texts), list(recent),
                                         max_facts=max(1, len(memory_texts)),
                                         max_tokens=self.limits.max_tokens)
                # 'grounded' defaults True even on failure. Only a consistent
                # detailed status backed by an actual attempt counts.
                if bounded.calls == before:
                    unknown += 1
                elif verdict.status == "supported" and verdict.grounded is True:
                    supported += 1
                elif verdict.status == "unsupported" and verdict.grounded is False:
                    unsupported += 1
                else:
                    unknown += 1
            except Exception:
                unknown += 1
        return VerificationReport(count, supported, unsupported, unknown, skipped, bounded.calls)
