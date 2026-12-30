"""Bounded generation, optional memory-claim review and owner-local session context."""
from dataclasses import replace
import time
from .contracts import Audit, Draft, Evidence, Mode, ProviderInput, Request, Result, Snapshot, Status, Turn, VerificationReport
from .evidence import AliasRegistry, index_facts, judge, key_of, validate_key
from .governor import Limits, route, select_facts
from .adapters.mnema import InconsistentSnapshot
from .context import SessionContext, ContextBusy, ContextStale, validate_session_id, turn_bytes
from .resources import RequestBudget, DeadlineExceeded, ResourceExhausted


class Orchestrator:
    def __init__(self, memory, provider, limits=None, aliases=None, verifier=None, context=None, clock=time.monotonic, retrieval_hints=None, selector=None):
        self.selector = selector
        self.retrieval_hints = retrieval_hints
        self.memory = memory
        self.provider = provider
        self.limits = limits or Limits()
        self.aliases = AliasRegistry(aliases)
        self.verifier = verifier
        self.context = context or SessionContext()
        self.clock = clock
        self._delivery_authority = object()

    def reset_session(self, session_id):
        self.context.reset(session_id)

    def memory_changed(self):
        """Host calls after committed memory changes; no store writes are performed here."""
        self.context.invalidate(self.memory.generation())

    def can_deliver(self, result, session_id=None):
        """Check immediately before delivery. The host still owns atomic send ordering."""
        if (not isinstance(result, Result) or result.status != Status.OK
                or result.delivery_authority is not self._delivery_authority):
            return False
        try:
            if self.memory.generation() != result.memory_generation:
                return False
            if result.delivery_nonce is None:
                return True
            return self.context.can_deliver(validate_session_id(session_id),
                                            result.memory_generation, result.delivery_nonce)
        except Exception:
            return False

    def respond(self, request: Request) -> Result:
        mode = Mode.NORMAL
        calls = supplied = context_turns = 0
        context_reset = False
        generation = lease = None
        verification = VerificationReport(applicable=False)
        unsafe_history = False
        budget = RequestBudget(self.limits, self.clock)

        def result(status, text, decisions=()):
            counts = {e: sum(d.evidence == e for d in decisions) for e in Evidence}
            return Result(status, text, Audit(mode, status, supplied, calls,
                          counts[Evidence.SUPPORTED], counts[Evidence.CONTRADICTED],
                          counts[Evidence.UNKNOWN], False, verification, budget.report(),
                          context_turns, context_reset), tuple(d.evidence for d in decisions), generation,
                          lease.nonce if status == Status.OK and lease is not None else None,
                          self._delivery_authority if status == Status.OK else None)

        def current():
            live = self.memory.generation()
            if live != generation:
                self.context.invalidate(live)
                return False
            return lease is None or self.context.is_active(lease)

        if (not isinstance(request, Request) or not isinstance(request.message, str)
                or not request.message.strip() or len(request.message) > self.limits.input_chars
                or (request.recall_key is not None and
                    (not isinstance(request.recall_key, str) or not key_of(request.recall_key)
                     or len(request.recall_key) > self.limits.input_chars))):
            return result(Status.INVALID, "Invalid or oversized request.")
        try:
            mode = route(request)
            request.message.encode("utf-8")
            if request.session_id is not None:
                validate_session_id(request.session_id)
            if request.recall_key is not None:
                validate_key(request.recall_key)
        except (ValueError, TypeError):
            return result(Status.INVALID, "Invalid mode, session, or recall key.")

        try:
            budget.check()
            snapshot = self.memory.snapshot()
            if not isinstance(snapshot, Snapshot) or type(snapshot.generation) is not int or snapshot.generation < 0:
                raise ValueError("Invalid snapshot")
            generation = snapshot.generation
            indexed = index_facts(snapshot.facts, snapshot.revoked_keys, self.aliases,
                                  self.limits.snapshot_records)
            if not current():
                return result(Status.STALE, "Memory changed. Please retry.")
            if request.recall_key is not None:
                self.context.invalidate(generation)
                fact = indexed.lookup(request.recall_key)
                text = (f"{fact.key} = {fact.value}" if fact else "No confirmed memory for that key.")
                if len(text) > self.limits.output_chars:
                    return result(Status.UNAVAILABLE, "Stored value exceeds the response limit.")
                budget.check()
                if not current():
                    return result(Status.STALE, "Memory changed. Please retry.")
                return result(Status.OK, text)

            if request.session_id is not None:
                lease = self.context.begin(request.session_id, generation)
                context_reset = lease.reset
            else:
                self.context.invalidate(generation)
            if mode == Mode.FAST:
                facts = ()
            elif self.selector:
                facts = self.selector(request.message, indexed, self.limits, lease.history if lease else ())
                if (not isinstance(facts, tuple) or len(facts) > self.limits.fact_count
                        or any(indexed.get(key_of(f.key)) != f for f in facts)
                        or sum(len(f.key)+len(f.value) for f in facts) > self.limits.fact_chars):
                    raise ValueError("Invalid selected facts")
            else:
                facts = select_facts(request.message, indexed, self.limits, self.retrieval_hints)
            supplied = len(facts)
            # Reserve the full serialized generation prompt allowance. This is intentionally
            # conservative. The SDK adapter measures actual JSON messages against that cap.
            prompt_cap = min(self.limits.generation_input_bytes, self.limits.total_input_bytes)
            raw = len(request.message.encode("utf-8")) + sum(
                len(f.key.encode("utf-8")) + len(f.value.encode("utf-8")) for f in facts)
            if raw > prompt_cap:
                raise ResourceExhausted("Request and facts exceed generation prompt budget")
            history, used = [], raw
            for turn in reversed(lease.history if lease else ()):
                size = turn_bytes(turn)
                if used + size > prompt_cap:
                    break
                history.append(turn)
                used += size
            history = tuple(reversed(history))
            context_turns = len(history)
            if not current():
                return result(Status.STALE, "Memory or session changed. Please retry.")
            tokens, timeout = budget.reserve(self.limits.generation_tokens, self.limits.timeout_seconds, prompt_cap)
            calls = 1
            draft = self.provider(ProviderInput(request.message, facts, mode,
                                               self.limits.output_chars, timeout, history, tokens, prompt_cap, budget.remaining, current))
            if not current():
                return result(Status.STALE, "Memory or session changed. Please retry.")
            budget.check()
            if (not isinstance(draft, Draft) or not isinstance(draft.text, str)
                    or not isinstance(draft.claims, tuple) or len(draft.claims) > self.limits.claims
                    or len(draft.text) > self.limits.output_chars):
                return result(Status.UNAVAILABLE, "Provider returned an invalid draft.")
            draft.text.encode("utf-8")
            decisions = tuple(judge(claim, indexed) for claim in draft.claims)
            # Judge only free-form text, and never forward prior conversation to the judge.
            if draft.text.strip():
                verification = VerificationReport()
                if self.verifier is not None:
                    try:
                        candidate_report = self.verifier.verify_with_budget(
                            draft.text, facts, request.message, current, budget)
                        if isinstance(candidate_report, VerificationReport) and candidate_report.applicable:
                            verification = candidate_report
                    except Exception:
                        pass
                if not current():
                    verification = replace(verification, discarded=True)
                    return result(Status.STALE, "Memory or session changed. Please retry.")
                # A useful generation completed in time. A late review is not counted as supported.
                if budget.remaining() <= 0 and verification.detected is not None:
                    verification = VerificationReport(verification.detected, unknown=verification.detected - verification.skipped,
                                                      skipped=verification.skipped, calls=verification.calls)
                if self.verifier is not None:
                    unsafe_history = bool(verification.detected is None or verification.unsupported
                                          or verification.unknown or verification.skipped)
            visible_keys = {key_of(f.key) for f in facts}
            sections = [draft.text.strip()] if draft.text.strip() else []
            by_key = {}
            for d in decisions:
                key = indexed.resolve(d.claim.key)
                old = by_key.get(key)
                if old is None or d.evidence == Evidence.CONTRADICTED:
                    by_key[key] = d
            for key, d in by_key.items():
                if d.evidence == Evidence.UNKNOWN:
                    sections.append("No confirmed memory supports the requested claim.")
                elif key not in visible_keys:
                    sections.append("A memory claim was checked but its value was not supplied for this request.")
                elif d.evidence == Evidence.CONTRADICTED:
                    sections.append(f"Correction from confirmed memory: {indexed[key].key} = {d.current}")
                else:
                    sections.append(f"Confirmed memory: {indexed[key].key} = {d.current}")
            text = "\n".join(dict.fromkeys(sections))
            if not text or len(text) > self.limits.output_chars:
                return result(Status.UNAVAILABLE, "Response exceeded the permitted output budget.")
            if not current():
                verification = replace(verification, discarded=True)
                return result(Status.STALE, "Memory or session changed. Please retry.")
            if lease is not None:
                historical_answer = ("Previous assistant response omitted after incomplete or unsupported memory review."
                                     if unsafe_history else text)
                self.context.commit(lease, Turn(request.message, historical_answer), self.memory.generation())
            return result(Status.OK, text, decisions)
        except (InconsistentSnapshot, ContextStale):
            verification = replace(verification, discarded=True)
            return result(Status.STALE, "Memory or session changed. Please retry.")
        except ContextBusy:
            return result(Status.BUSY, "Session is busy or context capacity is reached.")
        except DeadlineExceeded:
            return result(Status.TIMEOUT, "Response deadline exceeded. Please retry.")
        except ResourceExhausted:
            return result(Status.RESOURCE_EXHAUSTED, "Request resource budget exhausted.")
        except Exception:
            return result(Status.UNAVAILABLE, "Memory or response provider unavailable.")
        finally:
            if lease is not None:
                self.context.release(lease)
