"""SL06 regressions: simulated time and provider transport, real thread interleavings."""
import json
import threading
import unittest
from types import SimpleNamespace
from sophrometis_light import (
    ContextLimits, SessionContext, Turn, Draft, Fact, Limits, MnemaReadAdapter,
    Orchestrator, Request, Status, OpenAITextProvider, MistikguardVerifier,
    GuardLimits, VerificationStatus,
)
from sophrometis_light.context import ContextBusy, ContextStale
from sophrometis_light.resources import RequestBudget, ResourceExhausted, DeadlineExceeded
from tests.test_core import FakeStore
from tests.test_guard import Client, detector, judge


class Clock:
    def __init__(self):
        self.now = 0.0
    def __call__(self):
        return self.now
    def advance(self, seconds):
        self.now += seconds


class ContextTests(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()
        self.inputs = []
        self.memory = MnemaReadAdapter(self.store)
    def core(self, **kw):
        def generate(inp):
            self.inputs.append(inp)
            return Draft("answer " + inp.message)
        return Orchestrator(self.memory, generate, **kw)

    def test_stateless_by_default(self):
        c = self.core()
        c.respond(Request("first"))
        c.respond(Request("second"))
        self.assertEqual(self.inputs[-1].history, ())

    def test_session_continuity(self):
        c = self.core()
        c.respond(Request("first",session_id="A"))
        r = c.respond(Request("second",session_id="A"))
        self.assertEqual(self.inputs[-1].history, (Turn("first","answer first"),))
        self.assertEqual(r.audit.context_turns,1)
        self.assertEqual(r.memory_generation,1)

    def test_session_isolation(self):
        c = self.core()
        c.respond(Request("secret A",session_id="A"))
        c.respond(Request("second",session_id="B"))
        self.assertEqual(self.inputs[-1].history, ())

    def test_generation_invalidates_all_sessions(self):
        c = self.core()
        for s in ("A","B"):
            c.respond(Request("old",session_id=s))
        self.store.epoch += 1
        for s in ("A","B"):
            r = c.respond(Request("new",session_id=s))
            self.assertEqual(self.inputs[-1].history, ())
            self.assertTrue(r.audit.context_reset)
            self.assertIn("context was reset",r.notice)

    def test_proactive_invalidation_keeps_notice(self):
        c = self.core()
        c.respond(Request("old",session_id="A"))
        self.store.epoch += 1
        c.memory_changed()
        c.respond(Request("stateless"))
        r = c.respond(Request("new",session_id="A"))
        self.assertTrue(r.audit.context_reset)
        self.assertEqual(self.inputs[-1].history, ())

    def test_explicit_reset(self):
        c = self.core()
        c.respond(Request("old",session_id="A"))
        c.reset_session("A")
        c.respond(Request("new",session_id="A"))
        self.assertEqual(self.inputs[-1].history, ())

    def test_max_turns(self):
        c = self.core(context=SessionContext(ContextLimits(turns=2)))
        for i in range(4):
            c.respond(Request(str(i),session_id="A"))
        self.assertEqual([x.user for x in self.inputs[-1].history],["1","2"])

    def test_byte_budget_no_partial_turn(self):
        c = self.core(context=SessionContext(ContextLimits(bytes=12)))
        c.respond(Request("one",session_id="A")) # 3 + 10 =13, omitted
        c.respond(Request("x",session_id="A"))
        self.assertEqual(self.inputs[-1].history, ())
        c.respond(Request("y",session_id="A"))
        self.assertEqual(self.inputs[-1].history, (Turn("x","answer x"),))

    def test_byte_budget_unicode(self):
        ctx = SessionContext(ContextLimits(bytes=5))
        lease = ctx.begin("A",1)
        ctx.commit(lease, Turn("é","🙂"),1)
        self.assertEqual(ctx.begin("A",1).history, ())

    def test_input_cap_trims_old_turns(self):
        c = self.core(limits=Limits(generation_input_bytes=20))
        c.respond(Request("a",session_id="A"))
        c.respond(Request("b",session_id="A"))
        c.respond(Request("long prompt",session_id="A"))
        self.assertLessEqual(len(self.inputs[-1].history),1)

    def test_capacity_explicit_reset_frees_slot(self):
        c = self.core(context=SessionContext(ContextLimits(sessions=1)))
        c.respond(Request("first",session_id="A"))
        self.assertEqual(c.respond(Request("new",session_id="B")).status,Status.BUSY)
        c.reset_session("A")
        self.assertEqual(c.respond(Request("new",session_id="B")).status,Status.OK)

    def test_failed_first_turn_releases_slot(self):
        ctx = SessionContext(ContextLimits(sessions=1))
        c = Orchestrator(self.memory, lambda _: None, context=ctx)
        self.assertEqual(c.respond(Request("first",session_id="A")).status,Status.UNAVAILABLE)
        self.assertEqual(c.respond(Request("first",session_id="B")).status,Status.UNAVAILABLE)

    def test_failed_turn_not_committed(self):
        def generate(inp):
            self.inputs.append(inp)
            return None if inp.message=="fail" else Draft("ok")
        c = Orchestrator(self.memory,generate)
        c.respond(Request("first",session_id="A"))
        c.respond(Request("fail",session_id="A"))
        c.respond(Request("next",session_id="A"))
        self.assertEqual(self.inputs[-1].history,(Turn("first","ok"),))

    def test_recall_not_added_to_history(self):
        c = self.core()
        c.respond(Request("recall",recall_key="allergy",session_id="A"))
        c.respond(Request("new",session_id="A"))
        self.assertEqual(self.inputs[-1].history, ())

    def test_bad_session_id(self):
        c = self.core()
        for bad in ("", "a/b", "x"*129, 42):
            self.assertEqual(c.respond(Request("hello",session_id=bad)).status,Status.INVALID)

    def test_concurrent_same_session_busy(self):
        entered, release = threading.Event(),threading.Event()
        results = []
        def generate(inp):
            entered.set()
            if not release.wait(2): raise RuntimeError("test timed out")
            return Draft("ok")
        c = Orchestrator(self.memory,generate)
        th = threading.Thread(target=lambda:results.append(c.respond(Request("a",session_id="A"))))
        th.start()
        try:
            self.assertTrue(entered.wait(2))
            self.assertEqual(c.respond(Request("b",session_id="A")).status,Status.BUSY)
        finally:
            release.set(); th.join(3)
        self.assertEqual(results[0].status,Status.OK)

    def test_reset_during_generation_discards(self):
        c = None
        def generate(inp):
            c.reset_session("A")
            return Draft("old data")
        c = Orchestrator(self.memory,generate)
        r = c.respond(Request("hello",session_id="A"))
        self.assertEqual(r.status,Status.STALE)
        self.assertNotIn("old data",r.text)

    def test_old_lease_cannot_release_new_lease(self):
        ctx = SessionContext()
        old = ctx.begin("A",1)
        ctx.reset("A")
        new = ctx.begin("A",1)
        ctx.release(old)
        self.assertTrue(ctx.is_active(new))
        with self.assertRaises(ContextStale):
            ctx.commit(old,Turn("old","old"),1)

    def test_generation_regression_rejected(self):
        ctx = SessionContext()
        ctx.invalidate(2)
        with self.assertRaises(ContextStale):
            ctx.begin("A",1)

    def test_delivery_receipt_invalidated_by_reset(self):
        c = self.core()
        r = c.respond(Request("first",session_id="A"))
        self.assertTrue(c.can_deliver(r,"A"))
        self.assertFalse(c.can_deliver(r,"B"))
        c.reset_session("A")
        self.assertFalse(c.can_deliver(r,"A"))

    def test_delivery_receipt_invalidated_by_memory_change(self):
        c = self.core()
        r = c.respond(Request("first",session_id="A"))
        self.store.epoch += 1
        self.assertFalse(c.can_deliver(r,"A"))

    def test_delivery_receipt_invalidated_by_newer_commit(self):
        c = self.core()
        first = c.respond(Request("first",session_id="A"))
        second = c.respond(Request("second",session_id="A"))
        self.assertFalse(c.can_deliver(first,"A"))
        self.assertTrue(c.can_deliver(second,"A"))

    def test_unsupported_response_omitted_from_history(self):
        guard = MistikguardVerifier(Client(),"fake",detector=detector,detailed_judge=judge("unsupported",False))
        def generate(inp):
            self.inputs.append(inp)
            return Draft("I remember bogus detail." if inp.message=="first" else "ok")
        c = Orchestrator(self.memory,generate,verifier=guard)
        c.respond(Request("first",session_id="A"))
        c.respond(Request("second",session_id="A"))
        self.assertNotIn("bogus detail",str(self.inputs[-1].history))
        self.assertIn("omitted",self.inputs[-1].history[0].assistant)


class ResourceTests(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()
        self.memory = MnemaReadAdapter(self.store)
        self.clock = Clock()
        self.client = Client()
    def test_ledger_reservation_no_refund(self):
        b = RequestBudget(Limits(remote_calls=2,total_completion_tokens=120),self.clock)
        self.assertEqual(b.reserve(100,5,10),(100,5))
        self.assertEqual(b.reserve(100,5,10),(20,5))
        with self.assertRaises(ResourceExhausted): b.reserve(1,5,1)
        self.assertEqual(b.report().completion_tokens_reserved,120)

    def test_deadline_before_call(self):
        b = RequestBudget(Limits(total_timeout_seconds=1),self.clock)
        self.clock.advance(1)
        with self.assertRaises(DeadlineExceeded): b.reserve(10,5)

    def test_provider_timeout_clamped(self):
        seen=[]
        c=Orchestrator(self.memory,lambda inp: seen.append(inp) or Draft("ok"),
                       limits=Limits(total_timeout_seconds=3,timeout_seconds=15),clock=self.clock)
        c.respond(Request("hello"))
        self.assertEqual(seen[0].timeout_seconds,3)
        self.assertEqual(seen[0].max_tokens,1000)

    def test_late_generation_not_returned_or_committed(self):
        def generate(inp):
            self.clock.advance(2)
            return Draft("late private answer")
        c=Orchestrator(self.memory,generate,limits=Limits(total_timeout_seconds=1),clock=self.clock)
        r=c.respond(Request("hello",session_id="A"))
        self.assertEqual(r.status,Status.TIMEOUT)
        self.assertNotIn("late private answer",r.text)
        self.assertTrue(r.audit.resources.deadline_exceeded)

    def test_raw_input_over_budget_no_provider(self):
        c=Orchestrator(self.memory,lambda _: self.fail("provider called"),
                      limits=Limits(generation_input_bytes=2))
        r=c.respond(Request("hello"))
        self.assertEqual(r.status,Status.RESOURCE_EXHAUSTED)
        self.assertEqual(r.audit.resources.calls_reserved,0)

    def test_shared_call_limit_skips_judge(self):
        guard=MistikguardVerifier(self.client,"fake",detector=detector,detailed_judge=judge("supported",True))
        c=Orchestrator(self.memory,lambda _:Draft("I remember A"),limits=Limits(remote_calls=1),verifier=guard)
        r=c.respond(Request("editor"))
        self.assertEqual(r.status,Status.OK)
        self.assertEqual(r.audit.verification.status,VerificationStatus.INCOMPLETE)
        self.assertEqual(r.audit.resources.calls_reserved,1)
        self.assertEqual(len(self.client.requests),0)

    def test_shared_completion_budget_adjusts_judge_tokens(self):
        guard=MistikguardVerifier(self.client,"fake",detector=detector,detailed_judge=judge("supported",True))
        c=Orchestrator(self.memory,lambda _:Draft("I remember A"),
                       limits=Limits(generation_tokens=100,total_completion_tokens=150),verifier=guard)
        r=c.respond(Request("editor"))
        self.assertEqual(self.client.requests[0]["max_tokens"],50)
        self.assertEqual(r.audit.resources.completion_tokens_reserved,150)

    def test_shared_byte_budget_prevents_judge(self):
        def run(client,*args,**kwargs):
            client.chat.completions.create(messages=[{"content":"x"*100}],max_tokens=10)
        guard=MistikguardVerifier(self.client,"fake",detector=detector,detailed_judge=run)
        c=Orchestrator(self.memory,lambda _:Draft("I remember A"),
                       limits=Limits(generation_input_bytes=100,total_input_bytes=110),verifier=guard)
        r=c.respond(Request("editor"))
        self.assertEqual(len(self.client.requests),0)
        self.assertEqual(r.audit.verification.status,VerificationStatus.INCOMPLETE)
        self.assertEqual(r.audit.resources.input_bytes_reserved,100)

    def test_late_review_preserves_answer_not_verdict(self):
        def run(client,*a,**kw):
            client.chat.completions.create(max_tokens=10)
            self.clock.advance(2)
            return SimpleNamespace(status="supported",grounded=True)
        guard=MistikguardVerifier(self.client,"fake",detector=detector,detailed_judge=run)
        c=Orchestrator(self.memory,lambda _:Draft("I remember A"),
                       limits=Limits(total_timeout_seconds=1),clock=self.clock,verifier=guard)
        r=c.respond(Request("editor"))
        self.assertEqual(r.status,Status.OK)
        self.assertEqual(r.audit.verification.status,VerificationStatus.INCOMPLETE)
        self.assertTrue(r.audit.resources.deadline_exceeded)

    def test_judge_timeout_clamped_to_remaining(self):
        def gen(_): self.clock.advance(2); return Draft("I remember A")
        guard=MistikguardVerifier(self.client,"fake",detector=detector,detailed_judge=judge("supported",True))
        c=Orchestrator(self.memory,gen,limits=Limits(total_timeout_seconds=3),clock=self.clock,verifier=guard)
        c.respond(Request("editor"))
        self.assertEqual(self.client.options[0]["timeout"],1)


class SDKClient(Client):
    def create(self, **kw):
        self.requests.append(kw)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="answer"))])


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.client=SDKClient()
        self.store=FakeStore()
        self.memory=MnemaReadAdapter(self.store)

    def test_generation_sdk_limits_and_prompt(self):
        p=OpenAITextProvider(self.client,"fake","System")
        c=Orchestrator(self.memory,p,limits=Limits(generation_tokens=321))
        r=c.respond(Request("editor",session_id="A"))
        self.assertEqual(r.status,Status.OK)
        self.assertEqual(self.client.requests[0]["max_tokens"],321)
        self.assertEqual(self.client.options[0]["max_retries"],0)
        data=json.loads(self.client.requests[0]["messages"][1]["content"])
        self.assertEqual(data["confirmed_facts"],[{"key":"editor","value":"Vim"}])
        c.respond(Request("follow up",session_id="A"))
        data=json.loads(self.client.requests[-1]["messages"][1]["content"])
        self.assertEqual(data["prior_turns"],[{"user":"editor","assistant":"answer"}])

    def test_prompt_bytes_include_framing(self):
        p=OpenAITextProvider(self.client,"fake","x"*200)
        c=Orchestrator(self.memory,p,limits=Limits(generation_input_bytes=100))
        self.assertEqual(c.respond(Request("hello")).status,Status.RESOURCE_EXHAUSTED)
        self.assertEqual(self.client.requests,[])

    def test_optional_token_counter_receives_full_messages(self):
        seen=[]
        p=OpenAITextProvider(self.client,"fake","system",lambda msgs:seen.append(msgs) or 101,100)
        r=Orchestrator(self.memory,p).respond(Request("hello"))
        self.assertEqual(r.status,Status.RESOURCE_EXHAUSTED)
        self.assertEqual(len(seen[0]),2)
        self.assertEqual(self.client.requests,[])

    def test_deadline_during_prompt_preparation(self):
        clock=Clock()
        def count(msgs): clock.advance(2); return 1
        p=OpenAITextProvider(self.client,"fake","system",count,100)
        r=Orchestrator(self.memory,p,limits=Limits(total_timeout_seconds=1),clock=clock).respond(Request("hello"))
        self.assertEqual(r.status,Status.TIMEOUT)
        self.assertEqual(self.client.requests,[])

    def test_generation_change_during_prompt_preparation(self):
        def count(msgs): self.store.epoch+=1; return 1
        p=OpenAITextProvider(self.client,"fake","system",count,100)
        r=Orchestrator(self.memory,p).respond(Request("editor"))
        self.assertEqual(r.status,Status.STALE)
        self.assertEqual(self.client.requests,[])
