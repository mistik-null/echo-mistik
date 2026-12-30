"""Real Echo MnemaLight contract qualification (temporary DBs; no model/network).

Run with pinned Echo checkout on PYTHONPATH:
  PYTHONPATH=/path/to/echo-mistik python echo_memory_smoke.py
"""
from pathlib import Path
import tempfile
import threading
import unittest
from mnema_light import MnemaLight
from sophrometis_light import (
    Claim, Draft, MnemaReadAdapter, Orchestrator, Request, Status, Evidence,
    Mode, Fact,
)


class RealEchoMemorySmoke(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.store=MnemaLight(self.root)
        self.inputs=[]
        self.memory=MnemaReadAdapter(self.store)
    def core(self, draft=Draft("ok"), **kwargs):
        def generate(inp):
            self.inputs.append(inp)
            return draft
        return Orchestrator(self.memory,generate,**kwargs)

    def test_real_exact_recall(self):
        self.store.change("remember","editor","Vim")
        r=self.core().respond(Request("editor",recall_key="EDITOR"))
        self.assertEqual((r.status,r.text,r.audit.calls),(Status.OK,"editor = Vim",0))

    def test_read_only_file_bytes_unchanged(self):
        self.store.change("remember","editor","Vim")
        before=self.store.path.read_bytes()
        generation=self.store.generation()
        self.core().respond(Request("editor"))
        self.assertEqual(self.store.path.read_bytes(),before)
        self.assertEqual(self.store.generation(),generation)

    def test_correct_after_reopen(self):
        self.store.change("remember","editor","Vim")
        self.store.change("correct","editor","Kate")
        reopened=MnemaLight(self.root)
        r=Orchestrator(MnemaReadAdapter(reopened),lambda _:Draft("unused")).respond(Request("editor",recall_key="editor"))
        self.assertEqual(r.text,"editor = Kate")

    def test_forgotten_absent_from_real_entries(self):
        self.store.change("remember","editor","Vim")
        self.store.change("forget","editor")
        self.assertEqual(self.store.entries(),[])
        r=self.core(Draft("",(Claim("editor","Vim"),))).respond(Request("editor"))
        self.assertEqual(r.decisions,(Evidence.UNKNOWN,))
        self.assertNotIn("Vim",r.text)
        self.assertEqual(self.inputs[0].facts,())

    def test_explicit_restore_visible_only_new_value(self):
        self.store.change("remember","editor","Vim")
        self.store.change("forget","editor")
        self.store.change("remember","editor","Kate")
        r=self.core(Draft("",(Claim("editor","Vim"),))).respond(Request("editor"))
        self.assertEqual(r.decisions,(Evidence.CONTRADICTED,))
        self.assertIn("Kate",r.text)
        self.assertNotIn("Vim",r.text)

    def test_unconfirmed_proposal_and_dream_not_retrieved(self):
        e=self.store.generation()
        self.store.stage([{"key":"editor","value":"Vim"}],e)
        self.store.add_dream("Dream about editor Kate","reflection",e)
        self.core().respond(Request("editor"))
        self.assertEqual(self.inputs[0].facts,())

    def test_real_proposal_confirmation(self):
        self.store.stage([{"key":"editor","value":"Vim"}],self.store.generation())
        proposal,=self.store.proposals()
        self.store.change("remember","editor","Vim",proposal_id=proposal["id"])
        self.core().respond(Request("editor"))
        self.assertEqual(self.inputs[0].facts,(Fact("editor","Vim"),))

    def test_real_generation_invalidates_context(self):
        self.store.change("remember","editor","Vim")
        c=self.core()
        c.respond(Request("My editor is Vim",session_id="A"))
        self.store.change("correct","editor","Kate")
        r=c.respond(Request("editor",session_id="A"))
        self.assertTrue(r.audit.context_reset)
        self.assertEqual(self.inputs[-1].history,())
        self.assertEqual(self.inputs[-1].facts,(Fact("editor","Kate"),))

    def test_real_peer_update_while_provider_running(self):
        self.store.change("remember","editor","Vim")
        peer=MnemaLight(self.root)
        def generate(inp):
            peer.change("correct","editor","Kate")
            return Draft("old Vim")
        c=Orchestrator(self.memory,generate)
        r=c.respond(Request("editor",session_id="A"))
        self.assertEqual(r.status,Status.STALE)
        self.assertNotIn("Vim",r.text)

    def test_clear_invalidates_all_sessions_and_receipts(self):
        self.store.change("remember","editor","Vim")
        c=self.core()
        r=c.respond(Request("editor",session_id="A"))
        self.store.clear()
        c.memory_changed()
        self.assertFalse(c.can_deliver(r,"A"))
        next_result=c.respond(Request("editor",session_id="A"))
        self.assertTrue(next_result.audit.context_reset)
        self.assertEqual(self.inputs[-1].history,())
        self.assertEqual(self.inputs[-1].facts,())

    def test_preexisting_unicode_joiners(self):
        self.store.change("remember","avatar","Mistik 👩‍💻")
        r=self.core().respond(Request("avatar",recall_key="avatar"))
        self.assertEqual((r.status,r.text),(Status.OK,"avatar = Mistik 👩‍💻"))

    def test_real_owner_scope(self):
        other=MnemaLight(self.root/"other")
        self.store.change("remember","name","Ada")
        other.change("remember","name","Iris")
        a=self.core()
        b=Orchestrator(MnemaReadAdapter(other),lambda _:Draft("ok"))
        r=a.respond(Request("name",session_id="A"))
        b.respond(Request("name",session_id="A"))
        self.assertFalse(b.can_deliver(r,"A"))
        self.assertTrue(a.can_deliver(r,"A"))

    def test_unrelated_real_fact_not_sent(self):
        self.store.change("remember","allergy","peanuts")
        self.store.change("remember","editor","Vim")
        self.core().respond(Request("editor"))
        self.assertEqual(self.inputs[-1].facts,(Fact("editor","Vim"),))

    def test_real_natural_memory_retrieval_limited(self):
        self.store.change("remember","allergy","peanuts")
        self.core().respond(Request("Suggest a snack"))
        # Explicit finding: no inference/semantic alias links snack to allergy.
        # This is not a claim of safe dietary personalization.
        self.assertEqual(self.inputs[-1].facts,())

if __name__=="__main__":
    unittest.main(verbosity=2)
