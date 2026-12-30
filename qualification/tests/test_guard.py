"""SL05 contract tests. Mock remote transport; no credentials or network."""
import logging
import unittest
from types import SimpleNamespace
from sophrometis_light import (
    Claim, Draft, Fact, GuardLimits, MistikguardVerifier, MnemaReadAdapter,
    Orchestrator, Request, Status, VerificationReport, VerificationStatus,
)
from tests.test_core import FakeStore


class Client:
    def __init__(self):
        self.options = []
        self.requests = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
    def with_options(self, **kw):
        self.options.append(kw)
        return self
    def create(self, **kw):
        self.requests.append(kw)
        return object()


def detector(text):
    return [("remember", line) for line in text.split("\n") if "remember" in line]


def judge(status, grounded, seen=None, attempts=1):
    def run(client, model, sentence, facts, recent, **kwargs):
        if seen is not None:
            seen.append((sentence, facts, recent, kwargs))
        for _ in range(attempts):
            client.chat.completions.create(model=model, max_tokens=kwargs["max_tokens"])
        return SimpleNamespace(status=status, grounded=grounded, reason="secret diagnostic")
    return run


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.client = Client()
        self.facts = (Fact("editor","Vim"),)
        self.logger = logging.getLogger("mistikguard")
        old = self.logger.disabled
        self.addCleanup(setattr, self.logger, "disabled", old)

    def verify(self, text="I remember your editor.", fn=None, **kw):
        guard = MistikguardVerifier(self.client, "fake", detector=detector,
                                    detailed_judge=fn or judge("supported", True), **kw)
        return guard.verify(text, self.facts, "editor request", lambda: True)

    def test_supported_detected_only(self):
        r = self.verify()
        self.assertEqual(r.status, VerificationStatus.CANDIDATES_SUPPORTED)
        self.assertEqual((r.detected, r.supported, r.calls), (1,1,1))
        self.assertIn("other assertions were not checked", r.notice)

    def test_failed_grounded_true_not_supported(self):
        r = self.verify(fn=judge("failed", True))
        self.assertEqual(r.status, VerificationStatus.INCOMPLETE)
        self.assertEqual((r.supported,r.unknown), (0,1))

    def test_malformed_supported_is_unknown(self):
        r = self.verify(fn=judge("supported", False))
        self.assertEqual(r.unknown, 1)
        self.assertEqual(r.supported, 0)

    def test_unsupported_advisory(self):
        r = self.verify(fn=judge("unsupported", False))
        self.assertEqual(r.status, VerificationStatus.UNSUPPORTED)
        self.assertIn("lacked support", r.notice)

    def test_no_model_call_no_support(self):
        r = self.verify(fn=judge("supported", True, attempts=0))
        self.assertEqual((r.supported,r.unknown,r.calls), (0,1,0))

    def test_no_phrase_no_verification(self):
        r = self.verify("Your editor is Kate.")
        self.assertEqual(r.status, VerificationStatus.NO_CLAIMS_DETECTED)
        self.assertEqual(self.client.requests, [])

    def test_no_remote_client(self):
        r = MistikguardVerifier(detector=detector).verify("I remember your editor.", (), "", lambda: True)
        self.assertEqual((r.status,r.skipped,r.calls), (VerificationStatus.INCOMPLETE,1,0))

    def test_invalid_client_requires_with_options(self):
        with self.assertRaises(ValueError):
            MistikguardVerifier(object(), "fake")

    def test_client_model_pair_required(self):
        with self.assertRaises(ValueError):
            MistikguardVerifier(self.client)

    def test_bad_detector_shape(self):
        guard = MistikguardVerifier(detector=lambda _: [{"sentence":"fake"}])
        self.assertEqual(guard.verify("reply", (), "", lambda: True).status, VerificationStatus.NOT_CHECKED)

    def test_detector_cannot_invent_candidate(self):
        guard = MistikguardVerifier(detector=lambda _: [("p","not in reply")])
        self.assertEqual(guard.verify("reply", (), "", lambda: True).status, VerificationStatus.NOT_CHECKED)

    def test_detector_failure(self):
        def fail(_): raise RuntimeError("secret")
        r = MistikguardVerifier(detector=fail).verify("reply", (), "", lambda: True)
        self.assertEqual(r.status, VerificationStatus.NOT_CHECKED)
        self.assertNotIn("secret", str(r))

    def test_judge_budget_includes_retries(self):
        r = self.verify("remember A\nremember B\nremember C", fn=judge("supported", True, attempts=2),
                        limits=GuardLimits(candidates=3, calls=3))
        self.assertEqual((r.calls,r.supported,r.unknown,r.skipped), (3,1,1,1))
        self.assertEqual(len(self.client.requests), 3)

    def test_candidate_budget(self):
        r = self.verify("remember A\nremember B\nremember C", limits=GuardLimits(candidates=1))
        self.assertEqual((r.detected,r.supported,r.skipped,r.calls), (3,1,2,1))

    def test_mixed_unsupported_and_incomplete(self):
        r = self.verify("remember A\nremember B", fn=judge("unsupported", False),
                        limits=GuardLimits(candidates=1))
        self.assertEqual(r.status, VerificationStatus.UNSUPPORTED_AND_INCOMPLETE)

    def test_timeout_and_token_budget(self):
        self.verify(limits=GuardLimits(max_tokens=321, timeout_seconds=2.5))
        self.assertEqual(self.client.options,[{"max_retries":0,"timeout":2.5}])
        self.assertEqual(self.client.requests[0]["max_tokens"],321)

    def test_default_no_user_message_forwarding(self):
        seen = []
        self.verify(fn=judge("supported", True, seen))
        self.assertEqual(seen[0][1:3], (["editor = Vim"],[]))

    def test_opt_in_message(self):
        seen = []
        self.verify(fn=judge("supported", True, seen), include_current_message=True)
        self.assertEqual(seen[0][2], ["editor request"])

    def test_stale_before_judge(self):
        guard = MistikguardVerifier(self.client, "fake", detector=detector, detailed_judge=judge("supported", True))
        r = guard.verify("remember A", (), "", lambda: False)
        self.assertEqual(r.status, VerificationStatus.NOT_CHECKED)
        self.assertEqual(len(self.client.requests),0)

    def test_logging_reenabled_stops_verification(self):
        guard = MistikguardVerifier(self.client,"fake",detector=detector,detailed_judge=judge("supported",True))
        self.logger.disabled = False
        r = guard.verify("remember A", (), "", lambda: True)
        self.assertEqual(r.status, VerificationStatus.NOT_CHECKED)
        self.assertEqual(len(self.client.requests),0)

    def test_report_invariants(self):
        for kwargs in ({"detected":1, "supported":1}, {"detected":2,"unknown":1},
                       {"detected":None,"calls":1}, {"detected":-1}, {"calls":True}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                VerificationReport(**kwargs)

    def test_guard_invalid_budgets(self):
        for kwargs in ({"calls":0},{"candidates":9},{"max_tokens":True},{"timeout_seconds":31}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                GuardLimits(**kwargs)


class GuardPipelineTests(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()
        self.client = Client()
        self.memory = MnemaReadAdapter(self.store)
        old = logging.getLogger("mistikguard").disabled
        self.addCleanup(setattr, logging.getLogger("mistikguard"), "disabled", old)

    def test_unconfigured_notice(self):
        r = Orchestrator(self.memory, lambda _: Draft("Hello")).respond(Request("hello"))
        self.assertEqual(r.audit.verification.status, VerificationStatus.NOT_CHECKED)
        self.assertIn("not performed",r.display_text)
        self.assertFalse(r.audit.free_text_verified)

    def test_direct_recall_not_applicable(self):
        r = Orchestrator(self.memory, lambda _: Draft("unused")).respond(Request("editor", recall_key="editor"))
        self.assertEqual(r.audit.verification.status, VerificationStatus.NOT_APPLICABLE)
        self.assertEqual(r.notice,"")

    def test_structured_only_not_applicable(self):
        r = Orchestrator(self.memory, lambda _: Draft("",(Claim("editor","Kate"),))).respond(Request("editor"))
        self.assertEqual(r.audit.verification.status, VerificationStatus.NOT_APPLICABLE)

    def test_real_pipeline_advisory_and_privacy(self):
        seen = []
        guard = MistikguardVerifier(self.client,"fake",detector=detector,
                                     detailed_judge=judge("unsupported", False, seen))
        r = Orchestrator(self.memory,lambda _: Draft("I remember your editor is Kate."),verifier=guard).respond(Request("editor"))
        self.assertEqual(r.status,Status.OK)
        self.assertEqual(r.audit.calls,1)
        self.assertEqual(r.audit.verification.calls,1)
        self.assertEqual(seen[0][1],["editor = Vim"])
        self.assertNotIn("peanuts",str(seen))
        self.assertIn("lacked support",r.display_text)
        self.assertIn("Kate",r.text)  # intentionally advisory; no silent rewriting
        self.assertFalse(r.audit.free_text_verified)
        self.assertNotIn("secret diagnostic",str(r))

    def test_verifier_error_no_false_success(self):
        class Fail:
            def verify(self,*args): raise RuntimeError("secret")
        r = Orchestrator(self.memory,lambda _: Draft("Useful answer"),verifier=Fail()).respond(Request("editor"))
        self.assertEqual(r.status,Status.OK)
        self.assertEqual(r.audit.verification.status,VerificationStatus.NOT_CHECKED)
        self.assertNotIn("secret",str(r))

    def test_stale_during_review_discarded(self):
        def mutate(*a, **k):
            self.store.epoch += 1
            return judge("supported",True,attempts=0)(*a,**k)
        guard = MistikguardVerifier(self.client,"fake",detector=detector,detailed_judge=mutate)
        r = Orchestrator(self.memory,lambda _: Draft("I remember old data"),verifier=guard).respond(Request("editor"))
        self.assertEqual(r.status,Status.STALE)
        self.assertEqual(r.audit.verification.status,VerificationStatus.DISCARDED_STALE)
        self.assertNotIn("old data",r.display_text)
