"""SL04 deterministic tests. All data is synthetic; no model/network is used."""
import unittest
from sophrometis_light import (
    AliasRegistry, Claim, Draft, Evidence, EvidenceReason, Fact, Limits,
    MnemaReadAdapter, Orchestrator, Relation, Request, Status,
)
from sophrometis_light.evidence import index_facts, judge
from tests.test_core import FakeStore


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.facts = (Fact("editor", "Vim"), Fact("city", "Berlin"))
        self.index = index_facts(self.facts, ("employer",), {"text editor": "editor", "home town": "city"})

    def test_polarity_truth_table(self):
        for rel in Relation:
            for value in ("Vim", "Kate"):
                with self.subTest(relation=rel, value=value):
                    same = value == "Vim"
                    supported = same if rel == Relation.EQUALS else not same
                    d = judge(Claim("editor", value, rel), self.index)
                    self.assertEqual(d.evidence, Evidence.SUPPORTED if supported else Evidence.CONTRADICTED)
                    self.assertEqual(d.current, "Vim")

    def test_explicit_reasons(self):
        for value, relation, reason in [
            ("Vim", Relation.EQUALS, EvidenceReason.MATCH),
            ("Kate", Relation.EQUALS, EvidenceReason.MISMATCH),
            ("Vim", Relation.NOT_EQUALS, EvidenceReason.NEGATED_MATCH),
            ("Kate", Relation.NOT_EQUALS, EvidenceReason.NEGATED_MISMATCH),
        ]:
            with self.subTest(reason=reason):
                self.assertEqual(judge(Claim("editor", value, relation), self.index).reason, reason)

    def test_unknown_negative_never_supported(self):
        d = judge(Claim("absent", "value", Relation.NOT_EQUALS), self.index)
        self.assertEqual((d.evidence, d.reason, d.current), (Evidence.UNKNOWN, EvidenceReason.MISSING, None))

    def test_revoked_negative_never_supported(self):
        for rel in Relation:
            with self.subTest(rel=rel):
                d = judge(Claim("employer", "Old Company", rel), self.index)
                self.assertEqual((d.evidence, d.reason, d.current), (Evidence.UNKNOWN, EvidenceReason.REVOKED, None))

    def test_alias_exact(self):
        self.assertEqual(judge(Claim(" TEXT  EDITOR ", "Vim"), self.index).evidence, Evidence.SUPPORTED)

    def test_alias_canonical_lookup(self):
        self.assertEqual(self.index.lookup("home town"), Fact("city", "Berlin"))

    def test_alias_to_missing_key(self):
        idx = index_facts(self.facts, aliases={"work": "employer"})
        self.assertEqual(judge(Claim("work", "Company"), idx).reason, EvidenceReason.MISSING)

    def test_alias_to_revoked_key(self):
        idx = index_facts(self.facts, ("employer",), {"work": "employer"})
        self.assertEqual(judge(Claim("work", "Company"), idx).reason, EvidenceReason.REVOKED)

    def test_alias_cannot_resurrect(self):
        idx = index_facts((), ("editor",), {"text editor": "editor"})
        self.assertIsNone(idx.lookup("text editor"))

    def test_alias_registry_copies_host_config(self):
        source = {"work": "employer"}
        registry = AliasRegistry(source)
        source["work"] = "city"
        self.assertEqual(registry.resolve("work"), "employer")

    def test_alias_map_read_only(self):
        with self.assertRaises(TypeError):
            self.index.aliases.aliases["x"] = "city"

    def test_alias_normalization_collisions(self):
        with self.assertRaises(ValueError):
            AliasRegistry({"home town": "city", "HOME TOWN": "editor"})

    def test_alias_chains_cycles_and_identity(self):
        for aliases in ({"a":"b","b":"city"}, {"a":"b","b":"a"}, {"A":"a"}):
            with self.subTest(aliases=aliases), self.assertRaises(ValueError):
                AliasRegistry(aliases)

    def test_alias_shadows_active_key(self):
        with self.assertRaises(ValueError):
            index_facts(self.facts, aliases={"editor":"city"})

    def test_alias_shadows_revoked_key(self):
        with self.assertRaises(ValueError):
            index_facts(self.facts, ("employer",), {"employer":"city"})

    def test_conflicting_active_revoked(self):
        with self.assertRaises(ValueError):
            index_facts(self.facts, (" EDITOR ",))

    def test_alias_count_bound(self):
        with self.assertRaises(ValueError):
            AliasRegistry({f"alias{i}":"editor" for i in range(257)})

    def test_snapshot_count_bound_includes_revocations(self):
        with self.assertRaises(ValueError):
            index_facts(self.facts, ("employer",), max_records=2)

    def test_invalid_key_types_controls_and_size(self):
        for key in ("", " ", "a\x00b", "a\u202eb", "a\ud800b", "a\nb", "x"*257, 3):
            with self.subTest(key=repr(key)), self.assertRaises(ValueError):
                index_facts((Fact(key, "value"),))

    def test_invalid_values(self):
        for value in ("", " ", "a\x00b", "a\u202eb", "a\ud800b", "x"*8193, None):
            with self.subTest(value=repr(value)[:50]), self.assertRaises(ValueError):
                index_facts((Fact("key", value),))

    def test_valid_multiline_value(self):
        d = judge(Claim("key", "a\nb"), index_facts((Fact("key", "a\nb"),)))
        self.assertEqual(d.evidence, Evidence.SUPPORTED)

    def test_invalid_relation_not_silently_interpreted(self):
        with self.assertRaises(ValueError):
            judge(Claim("editor", "Vim", "not_equals"), self.index)

    def test_no_inferred_synonyms(self):
        self.assertEqual(judge(Claim("location", "Berlin"), self.index).evidence, Evidence.UNKNOWN)

    def test_unicode_normalized_value(self):
        d = judge(Claim("name", "Cafe\u0301"), index_facts((Fact("name", "Café"),)))
        self.assertEqual(d.evidence, Evidence.SUPPORTED)

    def test_punctuation_not_conflated(self):
        self.assertEqual(judge(Claim("editor", "Vim!"), self.index).evidence, Evidence.CONTRADICTED)

    def test_fact_order_keeps_original_label(self):
        idx = index_facts((Fact("Editor", "Vim"), Fact("EDITOR", "Vim")))
        self.assertEqual(idx["editor"].key, "Editor")

    def test_no_mutating_mapping(self):
        with self.assertRaises(TypeError):
            self.index["editor"] = Fact("editor", "Kate")


class SL04PipelineTests(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()
        self.memory = MnemaReadAdapter(self.store)
        self.inputs = []
        self.aliases = {"text application": "editor", "food sensitivity": "allergy"}
    def core(self, draft, **kwargs):
        def generate(inp):
            self.inputs.append(inp)
            return draft
        return Orchestrator(self.memory, generate, aliases=self.aliases, **kwargs)

    def test_alias_recall_no_model(self):
        r = self.core(Draft("unused")).respond(Request("recall", recall_key="text application"))
        self.assertEqual((r.status, r.text, r.audit.calls), (Status.OK, "editor = Vim", 0))

    def test_alias_retrieval_and_correction(self):
        r = self.core(Draft("", (Claim("text application", "Kate"),))).respond(Request("What is my text application?"))
        self.assertEqual(self.inputs[0].facts, (Fact("editor", "Vim"),))
        self.assertIn("editor = Vim", r.text)
        self.assertEqual(r.audit.contradicted, 1)
        self.assertNotIn("Kate", str(r))

    def test_alias_does_not_match_partial_words(self):
        self.core(Draft("ok")).respond(Request("food sensitivities"))
        self.assertEqual(self.inputs[0].facts, ())

    def test_alias_does_not_match_nonconsecutive_phrase(self):
        self.core(Draft("ok")).respond(Request("food and text sensitivity"))
        self.assertEqual(self.inputs[0].facts, ())

    def test_privacy_keeps_unrelated_facts_out(self):
        r = self.core(Draft("", (Claim("food sensitivity", "other"),))).respond(Request("text application"))
        self.assertEqual(self.inputs[0].facts, (Fact("editor","Vim"),))
        self.assertNotIn("peanuts", str(r))

    def test_deduplicate_alias_and_canonical_claims(self):
        r = self.core(Draft("", (Claim("editor", "Vim"), Claim("text application", "Kate")))).respond(Request("text application"))
        self.assertEqual(r.text, "Correction from confirmed memory: editor = Vim")
        self.assertEqual((r.audit.supported, r.audit.contradicted), (1, 1))

    def test_negated_contradiction_corrected(self):
        r = self.core(Draft("", (Claim("editor", "Vim", Relation.NOT_EQUALS),))).respond(Request("editor"))
        self.assertEqual(r.text, "Correction from confirmed memory: editor = Vim")

    def test_multiple_unknowns_continue_and_do_not_repeat_notes(self):
        r = self.core(Draft("Useful answer.", (Claim("missing", "one"), Claim("missing2", "two")))).respond(Request("help"))
        self.assertEqual(r.status, Status.OK)
        self.assertEqual(r.audit.unknown, 2)
        self.assertEqual(r.text.count("No confirmed memory"), 1)
        self.assertIn("Useful answer.", r.text)

    def test_tombstone_adapter_keeps_only_key(self):
        snap = self.memory.snapshot()
        self.assertEqual(snap.revoked_keys, ("old employer",))
        self.assertNotIn("old employer", [f.key for f in snap.facts])

    def test_record_limit_prevents_provider_call(self):
        r = self.core(Draft("unused"), limits=Limits(snapshot_records=1)).respond(Request("editor"))
        self.assertEqual(r.status, Status.UNAVAILABLE)
        self.assertEqual(len(self.inputs), 0)

    def test_tombstone_conflict_prevents_provider_call(self):
        self.store.rows.append({"label": "editor", "value": None})
        r = self.core(Draft("unused")).respond(Request("editor"))
        self.assertEqual(r.status, Status.UNAVAILABLE)
        self.assertEqual(len(self.inputs), 0)

    def test_malformed_provider_claim_not_silently_accepted(self):
        r = self.core(Draft("ok", (Claim("editor", "Vim", "not_equals"),))).respond(Request("editor"))
        self.assertEqual(r.status, Status.UNAVAILABLE)
        self.assertEqual(r.audit.supported, 0)

    def test_alias_snapshot_collision_prevents_provider_call(self):
        self.store.rows.append({"label": "text application", "value": "other"})
        r = self.core(Draft("unused")).respond(Request("editor"))
        self.assertEqual(r.status, Status.UNAVAILABLE)
        self.assertEqual(len(self.inputs), 0)

    def test_stale_after_alias_generation(self):
        def provider(_):
            self.store.rows[0] = {"label": "editor", "value": "Kate"}
            self.store.epoch += 1
            return Draft("", (Claim("text application", "Vim"),))
        r = Orchestrator(self.memory, provider, aliases=self.aliases).respond(Request("text application"))
        self.assertEqual(r.status, Status.STALE)
        self.assertNotIn("Vim", str(r))
