"""Preview SL10 bridge for one Echo process and one memory store."""
from contextlib import closing
from contextvars import ContextVar
from sophrometis_light.context import ContextStale
from hashlib import sha256

from flask import jsonify
from echo_app import config, provider
from echo_app.background import echo_dreams
from echo_app.estimate import build_visible_cognition
from echo_app.prompts import ECHO_FOUNDATION, build_conscience_context
from echo_app.sessions import get_or_create_session, sessions_lock
from echo_app.sl10_policy import EchoVerifier
from echo_app.sl11 import plan, select, arbitrate
from sophrometis_light import (MnemaReadAdapter, OpenAITextProvider,
                               Orchestrator, Request, SessionContext, Status)


def identity(sid):
    return sha256(sid.encode("utf-8", "surrogatepass")).hexdigest()


class EchoContext(SessionContext):
    def __init__(self):
        super().__init__()
        self.pending = {}
        self.ticket = ContextVar("ticket")

    def begin(self, session_id, generation):
        with self._lock:
            if self.pending.get(session_id) is not self.ticket.get():
                raise ContextStale("Request cancelled")
            return super().begin(session_id, generation)

    def reset(self, session_id):
        with self._lock:
            self.pending.pop(session_id, None)
            super().reset(session_id)

    def contains(self, sid, pattern):
        with self._lock:
            ticket = self.pending.get(sid)
            return bool(ticket and pattern.search(ticket[0])) or any(
                pattern.search(t.user) for t in self._history.get(sid, ()))

    def clear_all(self):
        with self._lock:
            for sid in set(self._history).union(self.pending):
                self.reset(sid)


context = EchoContext()
codes = {Status.STALE: 409, Status.BUSY: 409, Status.TIMEOUT: 504,
         Status.INVALID: 400, Status.RESOURCE_EXHAUSTED: 413}


def respond(session_id, message, api_key):
    store = config.echo_memory
    session = get_or_create_session(session_id, store.generation())
    sid = identity(session_id)
    ticket = [message]
    with context._lock:
        if sid in context.pending or len(context.pending) >= context.limits.sessions:
            return jsonify(error="Chat busy. Please retry."), 409
        context.pending[sid] = ticket
    token = context.ticket.set(ticket)
    try:
        return _run(store, session, sid, message, api_key)
    finally:
        context.ticket.reset(token)
        with context._lock:
            if context.pending.get(sid) is ticket:
                del context.pending[sid]


def _run(store, session, sid, message, api_key):
    mode, bounds, review = plan(message)
    keys = []
    limits = []
    try:
        with closing(provider.groq_client(api_key)) as client:
            generate = OpenAITextProvider(client, config.GROQ_MODEL,
                                          ECHO_FOUNDATION + "\n" + build_conscience_context() +
                                          "\nA saved city is only a possible home base. Never infer current location "
                                          "or live weather. Ask if location matters. Never treat earlier replies as facts.",
                                          completion_parameter="max_completion_tokens")

            def complete(inp):
                keys.extend(f.key for f in inp.facts)
                try:
                    return arbitrate(generate(inp), inp)
                except Exception as exc:
                    limits.append(provider.daily_limit_message(exc))
                    raise

            core = Orchestrator(MnemaReadAdapter(store), complete, context=context,
                                limits=bounds, selector=select,
                                verifier=EchoVerifier(client, config.GROQ_MODEL, review, store.recall))
            result = core.respond(Request(message, mode=mode, session_id=sid))
    except Exception:
        return jsonify(error="Staging chat unavailable. Please retry."), 502
    if result.status != Status.OK:
        if result.status == Status.UNAVAILABLE and limits and limits[0]:
            return jsonify(error=limits[0]), 429
        return jsonify(error=result.text), codes.get(result.status, 502)
    store.visit()
    with sessions_lock:
        cognition = session["cognition"] = build_visible_cognition(session, message)
    response = jsonify(reply=result.text, supplied_keys=keys, unsupported_claims=[],
                       context_notice=result.notice, cognition=cognition,
                       sophrometis={"mode": result.audit.mode.value,
                                    "verification": result.audit.verification.status.value,
                                    "supported": result.audit.supported,
                                    "contradicted": result.audit.contradicted,
                                    "judge_calls": result.audit.verification.calls,
                                    "local_supported": result.audit.verification.local_supported,
                                    "unsupported_count": result.audit.verification.unsupported},
                       memory_status=store.get_public_status(), dream_status=echo_dreams.get_public_status())
    if not core.can_deliver(result, sid):
        return jsonify(error="Memory or session changed. Please retry."), 409
    return response
