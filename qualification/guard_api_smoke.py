"""Opt-in real Mistikguard module contract smoke (fake transport, no network).

Run with the optional Mistikguard dependency installed:
    python guard_api_smoke.py

Not part of default unit discovery because the core has no runtime dependency.
"""
from types import SimpleNamespace
import unittest
from mistikguard.memory_audit import audit_reply
from sophrometis_light import Fact, GuardLimits, MistikguardVerifier, VerificationStatus, Limits
from sophrometis_light.resources import RequestBudget


class FakeSDK:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.calls = []
        self.options = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def with_options(self, **kw):
        self.options.append(kw)
        return self

    def create(self, **kw):
        self.calls.append(kw)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=next(self.replies)))])


class RealModuleContract(unittest.TestCase):
    def check(self, text, replies, **kw):
        client = FakeSDK(replies)
        verifier = MistikguardVerifier(client, "fake-model", **kw)
        r = verifier.verify(text, (Fact("favourite editor","Vim"),), "editor", lambda: True)
        return r, client

    def test_detected_supported(self):
        r, client = self.check("I remember your favourite editor is Vim.", ['{"supported":true,"reason":"match"}'])
        self.assertEqual(r.status, VerificationStatus.CANDIDATES_SUPPORTED)
        self.assertEqual(r.calls, 1)
        self.assertEqual(client.options[0]["max_retries"],0)

    def test_overlap_shortcut_bypassed(self):
        text = "I remember your favourite editor is Vim and you own a yacht."
        self.assertEqual(audit_reply(text, ["favourite editor = Vim"], []), [])
        r, client = self.check(text, ['{"supported":false,"reason":"unfounded addition"}'])
        self.assertEqual(r.status, VerificationStatus.UNSUPPORTED)
        self.assertEqual(len(client.calls),1)

    def test_failed_default_is_not_support(self):
        r, client = self.check("I remember your editor is Kate.", ["bad", "bad"])
        self.assertEqual(r.status, VerificationStatus.INCOMPLETE)
        self.assertEqual((r.unknown,r.calls), (1,2))
        self.assertEqual(len(client.calls),2)

    def test_budget_stops_upstream_retry(self):
        r, client = self.check("I remember your editor is Kate.", ["bad"], limits=GuardLimits(calls=1))
        self.assertEqual(r.status, VerificationStatus.INCOMPLETE)
        self.assertEqual(len(client.calls),1)

    def test_shared_budget_with_actual_judge_prompt(self):
        client = FakeSDK(['{"supported":true,"reason":"match"}'])
        verifier = MistikguardVerifier(client, "fake-model")
        budget = RequestBudget(Limits(total_completion_tokens=120, remote_calls=2, total_input_bytes=16000))
        budget.reserve(100, 5, 8000)
        r = verifier.verify_with_budget("I remember your favourite editor is Vim.",
                                         (Fact("favourite editor", "Vim"),), "editor", lambda: True, budget)
        self.assertEqual(r.status, VerificationStatus.CANDIDATES_SUPPORTED)
        self.assertEqual(client.calls[0]["max_tokens"], 20)
        self.assertEqual(budget.report().calls_reserved, 2)
        self.assertGreater(budget.report().input_bytes_reserved, 8000)

    def test_bare_assertion_outside_coverage(self):
        r, client = self.check("Your editor is Kate.", [])
        self.assertEqual(r.status, VerificationStatus.NO_CLAIMS_DETECTED)
        self.assertEqual(len(client.calls),0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
