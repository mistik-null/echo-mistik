# SPDX-License-Identifier: Apache-2.0
# Modified for the optional Sophrometis Light preview.
"""Chat sessions held in memory, context resets and the rate limit."""
import re
import threading
import time
from datetime import datetime, timedelta

from echo_app import config
from echo_app.estimate import build_visible_cognition
from mnema_light import MemoryConflict

sessions = {}
sessions_lock = threading.Lock()
ip_last_request = {}
ip_lock = threading.Lock()

CONTEXT_NOTICE = ("Confirmed memory changed, so this chat continues with a fresh context. "
                  "Earlier messages stay visible here but are no longer sent to the model.")


def take_context_notice(session):
    """Return the reset notice once, with the first successful reply after the reset."""
    due, session["context_reset"] = session["context_reset"], False
    return {"context_notice": CONTEXT_NOTICE} if due else {}


def get_or_create_session(session_id, epoch):
    now = datetime.now()
    cutoff = now - timedelta(minutes=config.SESSION_TIMEOUT_MINUTES)
    with sessions_lock:
        expired = [sid for sid, item in sessions.items() if item["last_activity"] < cutoff]
        for sid in expired:
            del sessions[sid]
            if config.SL08:
                from echo_app.sl08 import context, identity
                context.reset(identity(sid))
        session = sessions.get(session_id)
        if session and session["epoch"] > epoch:
            raise MemoryConflict("Memory changed. Please send your question again.")
        if session is None or session["epoch"] != epoch:
            if session is None or session["cleared"]:
                config.echo_memory.visit(new_session=True)
            lost_context = bool(session and (session["history"] or session["context_reset"]))
            session = {"history": [], "user_messages": [], "epoch": epoch, "turn": 0,
                       "context_reset": lost_context, "cleared": False,
                       "cognition": build_visible_cognition({"history": []}, "")}
            sessions[session_id] = session
        session["last_activity"] = now
        return session


def said_in_chat(session_id, topic):
    """Whether the user wrote "my <topic> is ..." in the messages this session still holds."""
    words = r"\s+".join(re.escape(word) for word in topic.split())
    statement = re.compile(rf"\bmy\s+{words}\s+(?:is|are|was|were)\s+\S", flags=re.IGNORECASE)
    if config.SL08:
        from echo_app.sl08 import context, identity
        return context.contains(identity(session_id), statement)
    with sessions_lock:
        session = sessions.get(session_id)
        return bool(session) and any(statement.search(text) for text in session["user_messages"])


def reset_session(session_id):
    if config.SL08:
        from echo_app.sl08 import context, identity
        context.reset(identity(session_id))
    with sessions_lock:
        session = sessions.get(session_id)
        if session:
            session["history"] = []
            session["user_messages"] = []
            session["context_reset"] = False
            session["turn"] += 1
            session["cognition"] = build_visible_cognition(session, "")
            session["last_activity"] = datetime.now()


def save_turn(session_id, session, turn, epoch, user_messages, reply):
    """Store a finished exchange, unless the chat or the memory changed while the model was answering."""
    with sessions_lock:
        if sessions.get(session_id) is not session or session["turn"] != turn or config.echo_memory.generation() != epoch:
            raise MemoryConflict("The conversation or memory changed. Please send your question again.")
        session["history"].extend([{"role": "user", "content": user_messages[-1]}, {"role": "assistant", "content": reply}])
        session["history"] = session["history"][-24:]
        session["user_messages"] = user_messages  # Untrimmed: older messages remain evidence for claim checks.
        session["turn"] += 1
        session["last_activity"] = datetime.now()
        cognition = session["cognition"] = build_visible_cognition(session, user_messages[-1])
        history_snapshot = list(session["history"])
        return cognition, history_snapshot, take_context_notice(session)


def clear_histories():
    with sessions_lock:
        # Drop the text but keep the entries, so open chats can be told that their context was reset.
        for session in sessions.values():
            session["context_reset"] = session["context_reset"] or bool(session["history"])
            session["history"] = []
            session["user_messages"] = []
            session["cleared"] = True


def check_rate_limit(ip):
    now = time.time()
    with ip_lock:
        if now - ip_last_request.get(ip, 0) < config.RATE_LIMIT_SECONDS: return False
        ip_last_request[ip] = now
        return True
