import unittest
from dataclasses import asdict
from sophrometis_light import *
from sophrometis_light.evidence import index_facts, judge
from sophrometis_light.governor import route, select_facts


class FakeStore:
    def __init__(self):
        self.epoch = 1
        self.rows = [{"label": "editor", "value": "Vim"}, {"label": "allergy", "value": "peanuts"},
                     {"label": "old employer", "value": None}]
    def generation(self):
        return self.epoch
    def entries(self):
        return list(self.rows)
    def change(self, *args):
        raise AssertionError("Unexpected write")


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()
        self.memory = MnemaReadAdapter(self.store)
        self.calls = []
    def core(self, draft=Draft("General answer"), provider=None, limits=None):
        def generate(inp):
            self.calls.append(inp)
            return draft
        return Orchestrator(self.memory, provider or generate, limits)

    def test_exact_recall_uses_no_model(self):
        r = self.core().respond(Request("Recall editor", recall_key="EDITOR"))
        self.assertEqual((r.status, r.text, r.audit.calls), (Status.OK, "editor = Vim", 0))
        self.assertEqual(self.calls, [])
    def test_unknown_exact_recall_does_not_block(self):
        r = self.core().respond(Request("Recall unknown", recall_key="unknown"))
        self.assertEqual(r.status, Status.OK)
        self.assertIn("No confirmed", r.text)
    def test_tombstone_excluded(self):
        self.assertNotIn("old employer", [f.key for f in self.memory.snapshot().facts])
    def test_relevant_only(self):
        r = self.core().respond(Request("What is my editor?"))
        self.assertEqual(r.status, Status.OK)
        self.assertEqual(self.calls[0].facts, (Fact("editor", "Vim"),))
    def test_unrelated_not_sent(self):
        self.core().respond(Request("What is the weather?"))
        self.assertEqual(self.calls[0].facts, ())
    def test_fast_skips_memory_supply(self):
        self.core().respond(Request("hello"))
        self.assertEqual(self.calls[0].mode, Mode.FAST)
        self.assertEqual(self.calls[0].facts, ())
    def test_deep_is_bounded(self):
        r = self.core().respond(Request("Analyze my editor"))
        self.assertEqual((r.audit.mode, r.audit.calls), (Mode.DEEP, 1))
    def test_explicit_mode(self):
        r = self.core().respond(Request("Hello", mode=Mode.DEEP))
        self.assertEqual(r.audit.mode, Mode.DEEP)
    def test_invalid_mode(self):
        self.assertEqual(self.core().respond(Request("hello", mode="random")).status, Status.INVALID)
    def test_empty(self):
        self.assertEqual(self.core().respond(Request("  ")).status, Status.INVALID)
    def test_oversized_input(self):
        self.assertEqual(self.core(limits=Limits(input_chars=3)).respond(Request("hello")).status, Status.INVALID)
    def test_invalid_recall(self):
        self.assertEqual(self.core().respond(Request("recall", recall_key=" ")).status, Status.INVALID)
    def test_supported(self):
        r = self.core(Draft("", (Claim("editor", "Vim"),))).respond(Request("editor"))
        self.assertEqual(r.status, Status.OK)
        self.assertEqual(r.audit.supported, 1)
        self.assertIn("editor = Vim", r.text)
    def test_contradicted_corrected(self):
        r = self.core(Draft("", (Claim("editor", "Kate"),))).respond(Request("editor"))
        self.assertEqual(r.status, Status.OK)
        self.assertEqual(r.audit.contradicted, 1)
        self.assertIn("Vim", r.text)
        self.assertNotIn("Kate", r.text)
    def test_unknown_does_not_block_other_text(self):
        r = self.core(Draft("Try a new hobby.", (Claim("job", "pilot"),))).respond(Request("recommend hobbies"))
        self.assertEqual(r.status, Status.OK)
        self.assertEqual(r.audit.unknown, 1)
        self.assertIn("Try a new hobby.", r.text)
        self.assertNotIn("pilot", r.text)
    def test_no_unrelated_value_rendered(self):
        r = self.core(Draft("", (Claim("allergy", "other"),))).respond(Request("editor"))
        self.assertEqual(r.audit.contradicted, 1)
        self.assertNotIn("peanuts", str(r))
    def test_free_text_not_claimed_verified(self):
        r = self.core(Draft("Your editor is Kate.")).respond(Request("editor"))
        self.assertFalse(r.audit.free_text_verified)
        self.assertEqual(r.audit.supported, 0)
    def test_audit_no_content(self):
        r = self.core(Draft("", (Claim("editor", "Vim"),))).respond(Request("editor"))
        self.assertNotIn("Vim", str(asdict(r.audit)))
        self.assertNotIn("editor", str(asdict(r.audit)))
    def test_budget(self):
        self.core(limits=Limits(fact_chars=3)).respond(Request("editor"))
        self.assertEqual(self.calls[0].facts, ())
    def test_fact_count(self):
        self.core(limits=Limits(fact_count=1)).respond(Request("editor allergy"))
        self.assertEqual(len(self.calls[0].facts), 1)
    def test_output_budget(self):
        r = self.core(Draft("abcdef"), limits=Limits(output_chars=3)).respond(Request("editor"))
        self.assertEqual(r.status, Status.UNAVAILABLE)
    def test_claim_count(self):
        r = self.core(Draft("", (Claim("editor", "Vim"),)*2), limits=Limits(claims=1)).respond(Request("editor"))
        self.assertEqual(r.status, Status.UNAVAILABLE)
    def test_invalid_provider_output(self):
        r = self.core(provider=lambda _: "not a draft").respond(Request("editor"))
        self.assertEqual(r.status, Status.UNAVAILABLE)
    def test_empty_draft(self):
        self.assertEqual(self.core(Draft("")).respond(Request("editor")).status, Status.UNAVAILABLE)
    def test_provider_failure_sanitized(self):
        def fail(_):
            raise RuntimeError("secret API key")
        r = self.core(provider=fail).respond(Request("editor"))
        self.assertEqual(r.status, Status.UNAVAILABLE)
        self.assertNotIn("secret", str(r))
    def test_stale_after_provider(self):
        def change(_):
            self.store.epoch += 1
            return Draft("old value")
        r = self.core(provider=change).respond(Request("editor"))
        self.assertEqual(r.status, Status.STALE)
        self.assertNotIn("old value", r.text)
    def test_stale_during_snapshot(self):
        def change():
            self.store.epoch += 1
            return self.store.rows
        self.store.entries = change
        r = self.core().respond(Request("editor"))
        self.assertEqual(r.status, Status.STALE)
        self.assertEqual(r.audit.calls, 0)
    def test_conflicting_snapshot_fails(self):
        self.store.rows.append({"label": "EDITOR", "value": "Kate"})
        r = self.core().respond(Request("editor"))
        self.assertEqual(r.status, Status.UNAVAILABLE)
        self.assertEqual(r.audit.calls, 0)
    def test_memory_failure_no_provider(self):
        def fail():
            raise OSError("private path")
        self.store.entries = fail
        r = self.core().respond(Request("editor"))
        self.assertEqual(r.status, Status.UNAVAILABLE)
        self.assertEqual(r.audit.calls, 0)
    def test_unicode_keys(self):
        self.assertEqual(judge(Claim("ＥＤＩＴＯＲ", "Vim"), index_facts([Fact("editor", "Vim")])).evidence, Evidence.SUPPORTED)
    def test_case_sensitive_value(self):
        self.assertEqual(judge(Claim("code", "us"), index_facts([Fact("code", "US")])).evidence, Evidence.CONTRADICTED)
    def test_duplicate_equivalent(self):
        self.assertEqual(len(index_facts([Fact(" Editor ", "Vim"), Fact("editor", "Vim")])), 1)
    def test_valid_limits(self):
        for args in ({"fact_count": 0}, {"input_chars": True}, {"timeout_seconds": 0}):
            with self.assertRaises(ValueError):
                Limits(**args)
    def test_no_write_surface_required(self):
        self.assertFalse(hasattr(self.memory, "change"))
        self.core().respond(Request("Forget my editor"))
        self.assertEqual(self.store.epoch, 1)
        self.assertEqual(self.store.rows[0]["value"], "Vim")
    def test_tombstone_claim_unknown(self):
        r = self.core(Draft("", (Claim("old employer", "Nordwind"),))).respond(Request("old employer"))
        self.assertEqual(r.audit.unknown, 1)
        self.assertNotIn("Nordwind", r.text)
    def test_timeout_budget_forwarded(self):
        self.core(limits=Limits(timeout_seconds=2.5)).respond(Request("editor"))
        self.assertEqual(self.calls[0].timeout_seconds, 2.5)


if __name__ == "__main__":
    unittest.main()
