#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Anonimos Web
"""
Echo v0.4.0 — local companion with Mnema Light
"""

from flask import Flask, request, jsonify, Response
import time
import json
import logging
import re
import threading
import os
import sqlite3
from html import escape
from pathlib import Path
from datetime import datetime, timedelta
from mistikguard.audit_judge import SUPPORTED, UNSUPPORTED, judge_claim_detailed
from mistikguard.memory_audit import audit_reply
from echo_app import config, provider
from echo_app.estimate import build_visible_cognition
from echo_app.prompts import build_chat_messages
from mnema_light import MemoryInput, MemoryConflict, MemoryMissing

# Mistikguard logs claims at debug level and raw provider errors as warnings. Both can contain chat text.
logging.getLogger("mistikguard").disabled = True


background_cognition_lock = threading.Lock()
last_background_cognition = 0.0


def combine_older_messages(messages):
    """Fit every message into the entries the judge reads, by joining the oldest into one."""
    extra = len(messages) - config.JUDGE_MESSAGE_LIMIT
    if extra <= 0:
        return messages
    return ["\n- ".join(messages[:extra + 1])] + messages[extra + 1:]


def find_unsupported_claims(api_key, reply, user_messages, epoch):
    """Return sentences in the reply that claim a memory the judge found no support for.
    The check is advisory: any failure yields no claims, and errors are logged by type only.
    """
    unsupported = []
    try:
        facts = [f"{row['label']} = {row['value']}" for row in config.echo_memory.entries()]
        flagged = audit_reply(reply, facts, user_messages)[:config.MAX_CLAIM_CHECKS]
        if not flagged:
            return []
        client = provider.groq_client(api_key, timeout=config.CLAIM_CHECK_TIMEOUT_SECONDS, max_retries=0)
        for claim in flagged:
            current, relevant = config.echo_memory.snapshot(claim["sentence"])
            if current != epoch:
                break  # The caller discards this reply, so do not send anything more.
            result = judge_claim_detailed(client, config.GROQ_MODEL, claim["sentence"],
                                          [f"{fact['key']} = {fact['value']}" for fact in relevant],
                                          combine_older_messages(user_messages))
            if result.status == UNSUPPORTED:
                unsupported.append(claim["sentence"])
            elif result.status != SUPPORTED:
                app.logger.warning("Memory claim check gave no verdict")
    except Exception as exc:
        app.logger.warning("Memory claim check failed (%s)", type(exc).__name__)
    return unsupported


def suggest_memories(client, history, epoch):
    if not config.echo_memory.reserve_job("suggest", epoch, config.MEMORY_EXTRACTION_COOLDOWN_SECONDS):
        return
    user_turns = [m["content"][:360] for m in history[-24:] if m["role"] == "user"]
    prompt = (
        'Suggest up to five stable preferences or project facts explicitly stated by the user. '
        'Return a JSON object with a "suggestions" array of objects with "key" and "value". '
        'Give each topic a short reusable key, e.g. "editor". Skip credentials, sensitive '
        'personal details, assumptions, and temporary observations. Use an empty array if unsure.'
    )
    response = client.chat.completions.create(
        model=config.GROQ_MODEL, messages=[{"role": "system", "content": prompt},
                                  {"role": "user", "content": json.dumps(user_turns, ensure_ascii=False)}],
        temperature=0.2, max_completion_tokens=1200)
    raw = (response.choices[0].message.content or "").strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[-1].removesuffix("```").strip()
    try:
        data = json.loads(raw)
    except ValueError:
        return
    if isinstance(data, dict):
        config.echo_memory.stage(data.get("suggestions"), epoch)


class EchoDreamState:
    """Display-only observations from conversations."""

    def get_public_status(self):
        return config.echo_memory.dream_status()

    def detect_local_patterns(self, history, epoch):
        user_msgs = [
            m.get("content", "")
            for m in history
            if m.get("role") == "user" and isinstance(m.get("content", ""), str)
        ]
        if len(user_msgs) < 3:
            return False

        combined = " ".join(user_msgs[-10:]).lower()
        avg_words = sum(len(msg.split()) for msg in user_msgs[-10:]) / max(1, len(user_msgs[-10:]))
        q_count = sum(1 for msg in user_msgs[-10:] if "?" in msg)

        observations = []
        if q_count >= max(2, len(user_msgs[-10:]) // 2):
            observations.append("Questions keep shaping the thread. Curiosity is steering this conversation.")
        if avg_words < 7:
            observations.append("The messages are concise. This feels practical, focused, or still forming.")
        elif avg_words > 28:
            observations.append("The conversation has room to breathe. The person seems to be thinking through something in full.")
        if any(w in combined for w in ["build", "project", "code", "design", "create", "implement"]):
            observations.append("A maker's thread is present here — ideas are being turned into something concrete.")
        if any(w in combined for w in ["meaning", "alive", "soul", "conscious", "identity", "presence"]):
            observations.append("The thread keeps returning to identity and presence, not only utility.")

        added = False
        for observation in observations[:2]:
            added = config.echo_memory.add_dream(observation, "pattern", epoch) or added
        return added

    def maybe_generate_reflection(self, client, model, history, epoch):
        if len(history) < config.BACKGROUND_COGNITION_MIN_MESSAGES:
            return False

        if not config.echo_memory.reserve_job("reflect", epoch, config.DREAM_COOLDOWN_SECONDS):
            return False

        convo_lines = []
        for m in history[-16:]:
            role = m.get("role", "")
            content = m.get("content", "")
            if not isinstance(content, str):
                continue
            label = "USER" if role == "user" else "ECHO"
            convo_lines.append(f"{label}: {content[:260]}")
        convo = "\n".join(convo_lines)

        prompt = f"""You are generating ONE lightweight reflective dream note for Echo.
Echo is the simpler public echo of Mistik. This note should be subtle, honest, and observational.

Write ONE sentence under 26 words.
It should notice a meaningful pattern in the recent conversation, not flatter the user.
No claims of consciousness. No dependency language. No sentimental clichés.
Do not say "I feel connected" or anything similar.

Conversation:
{convo}

Return only the sentence."""

        try:
            resp = client.chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.78,
                max_completion_tokens=700,
            )
            thought = resp.choices[0].message.content.strip().strip('"').strip("'")
            return config.echo_memory.add_dream(thought, "reflection", epoch)
        except Exception as e:
            print("Echo dream reflection error:", type(e).__name__)
            return False

echo_dreams = EchoDreamState()


def schedule_background_cognition(api_key, history_snapshot, epoch):
    global last_background_cognition

    if len(history_snapshot) < config.BACKGROUND_COGNITION_MIN_MESSAGES:
        return

    now = time.time()
    with background_cognition_lock:
        if now - last_background_cognition < 8:
            return
        last_background_cognition = now

    def _worker():
        try:
            client = provider.groq_client(api_key)
            echo_dreams.detect_local_patterns(history_snapshot, epoch)
            suggest_memories(client, history_snapshot, epoch)
            echo_dreams.maybe_generate_reflection(client, config.GROQ_MODEL, history_snapshot, epoch)
        except Exception as e:
            print("Echo background cognition error:", type(e).__name__)

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()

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


def reset_session(session_id):
    with sessions_lock:
        session = sessions.get(session_id)
        if session:
            session["history"] = []
            session["user_messages"] = []
            session["context_reset"] = False
            session["turn"] += 1
            session["cognition"] = build_visible_cognition(session, "")
            session["last_activity"] = datetime.now()


def check_rate_limit(ip):
    now = time.time()
    with ip_lock:
        if now - ip_last_request.get(ip, 0) < config.RATE_LIMIT_SECONDS: return False
        ip_last_request[ip] = now
        return True


def web_file(name):
    return Path(config.BASE_DIR, "echo_app", "web", name).read_text(encoding="utf-8")


CHAT_PAGE = (web_file("chat.html").replace("__ECHO_CSS__", web_file("chat.css"))
             .replace("__ECHO_JS__", web_file("chat.js")))
FACE_SVG = web_file("face.svg")

app = Flask(__name__)


@app.before_request
def require_local_host():
    # A website can point its own domain at 127.0.0.1 (DNS rebinding). Its Host header gives it away.
    if not re.fullmatch(r"(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?", request.headers.get("Host", ""),
                        flags=re.IGNORECASE):
        return jsonify(error="Open Echo at http://127.0.0.1 or http://localhost."), 403


@app.after_request
def keep_local_responses_private(response):
    response.headers["Cache-Control"] = "no-store"
    return response

@app.route("/")
def index():
    return Response(CHAT_PAGE.replace("__ECHO_MODEL__", escape(config.GROQ_MODEL)), mimetype="text/html")

@app.route("/echo-image")
def echo_image():
    img_path = os.path.join(config.BASE_DIR, "echo.jpg")
    if os.path.exists(img_path):
        with open(img_path, "rb") as f:
            data = f.read()
        return Response(data, mimetype="image/jpeg")
    return face_image_svg()

@app.route("/echo-gif")
def echo_gif():
    gif_path = os.path.join(config.BASE_DIR, "echo.gif")
    if os.path.exists(gif_path):
        with open(gif_path, "rb") as f:
            data = f.read()
        return Response(data, mimetype="image/gif")
    # fallback to static if gif not found
    return echo_image()

@app.route("/face")
def face_image():
    return face_image_svg()

def face_image_svg():
    return Response(FACE_SVG, mimetype="image/svg+xml")

def known_key(label):
    """Find a current or forgotten key. Text that cannot be a key was never saved."""
    try:
        return config.echo_memory.lookup(label)
    except MemoryInput:
        return None


def memory_reply(message):
    """Handle explicit local operations and exact-key questions without an API call."""
    command, _, rest = message.partition(" ")
    command = command.casefold()
    rest = rest.strip()
    # Only explicit memory requests are parsed as writes. General chat cannot edit the store.
    natural = message.strip().removesuffix(".").removesuffix("?")
    if not command.startswith("/"):
        for pattern, operation in (
            (r"remember (?:that )?my (.+?) (?:is|are) (.+)", "/remember"),
            (r"(?:correct|update|change) my (.+?) to (.+)", "/correct"),
            (r"forget my (.+)", "/forget"),
            (r"(?:do you remember|what do you remember about) my (.+)", "/recall"),
        ):
            match = re.fullmatch(pattern, natural, flags=re.IGNORECASE)
            if match:
                if operation != "/remember":
                    known = known_key(match.group(1))
                    if known is None:
                        return None  # An ordinary sentence, not a request about a saved key.
                    if known["value"] is None:
                        return f"No confirmed memory for {known['label']}."
                command = operation
                rest = " = ".join(match.groups())
                break
    if command in {"/remember", "/correct"}:
        key, sep, value = rest.partition("=")
        if not sep:
            raise MemoryInput(f"Use {command} key = value.")
        row = config.echo_memory.change(command[1:], key, value)
        return f"Saved {row['label']} = {row['value']} (revision {row['revision']})."
    if command == "/forget":
        row = config.echo_memory.change("forget", rest)
        return f"Forgot {row['label']}."
    if command == "/recall":
        row = config.echo_memory.recall(rest)
        return f"{row['label']} = {row['value']}" if row else f"No confirmed memory for {rest}."
    if command == "/memories":
        entries = config.echo_memory.entries()
        return "\n".join(f"{r['label']} = {r['value']}" for r in entries) or "No confirmed memories yet."
    if command.startswith("/"):
        raise MemoryInput("Use /remember, /correct, /recall, /forget or /memories.")
    question = re.fullmatch(r"(?:what is|what are|what's)\s+my\s+(.+)", message.rstrip("?").strip(),
                            flags=re.IGNORECASE)
    if question:
        row = known_key(question.group(1))
        if row:
            if row["value"] is None:
                return f"No confirmed memory for {row['label']}."
            return f"{row['label']} = {row['value']}"
    return None


@app.errorhandler(MemoryInput)
def invalid_memory(error):
    return jsonify(error=str(error)), 400


@app.errorhandler(MemoryConflict)
def changed_memory(error):
    return jsonify(error=str(error)), 409


@app.errorhandler(MemoryMissing)
def missing_memory(error):
    return jsonify(error=str(error)), 404


@app.errorhandler(sqlite3.Error)
@app.errorhandler(OSError)
def storage_error(error):
    app.logger.error("Local storage operation failed (%s)", type(error).__name__)
    return jsonify(error="Local storage is unavailable. Check the data folder and retry."), 503


def json_object():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise MemoryInput("Send a JSON object.")
    return body


@app.get("/memory")
def memory_page():
    return Response(web_file("memory.html"), mimetype="text/html")


@app.route("/api/memory", methods=["GET", "POST"])
def manage_memory():
    if request.method == "GET":
        if "history" in request.args:
            return jsonify(changes=config.echo_memory.history(request.args["history"]))
        return jsonify(facts=config.echo_memory.entries(), suggestions=config.echo_memory.proposals())
    body = json_object()
    candidate = body.get("proposal_id")
    if candidate is not None and (type(candidate) is not int or candidate < 1):
        raise MemoryInput("Invalid suggestion ID.")
    if body.get("action") == "dismiss":
        if candidate is None:
            raise MemoryInput("Select a suggestion.")
        config.echo_memory.dismiss(candidate)
        return jsonify(ok=True)
    action = body.get("action")
    if not isinstance(action, str):
        raise MemoryInput("Specify a memory action.")
    row = config.echo_memory.change(action, body.get("key"), body.get("value"), body.get("revision"), candidate)
    return jsonify(ok=True, fact=row)


@app.route("/chat", methods=["POST"])
def chat():
    data = json_object()
    session_id = data.get("session_id")
    raw = data.get("message")
    if not isinstance(session_id, str) or not 1 <= len(session_id) <= 200:
        raise MemoryInput("Invalid session.")
    if not isinstance(raw, str) or not 0 < len(raw.strip()) <= config.MAX_MESSAGE_LENGTH:
        raise MemoryInput(f"Enter a message of up to {config.MAX_MESSAGE_LENGTH} characters.")
    message = raw.strip()
    local = memory_reply(message)
    if local is not None:
        session = get_or_create_session(session_id, config.echo_memory.generation())
        with sessions_lock:
            notice = take_context_notice(session)
        return jsonify(reply=local, local=True, memory_status=config.echo_memory.get_public_status(),
                       dream_status=echo_dreams.get_public_status(), **notice)
    api_key = data.get("api_key")
    if not provider.validate_api_key(api_key):
        raise MemoryInput("Enter a Groq key for chat. Local memory commands work without one.")
    if not check_rate_limit(request.remote_addr or "unknown"):
        return jsonify(error="Please wait a moment before sending another chat message."), 429

    epoch, facts = config.echo_memory.snapshot(message)
    session = get_or_create_session(session_id, epoch)
    with sessions_lock:
        history = list(session["history"])
        user_messages = session["user_messages"] + [message]
        turn = session["turn"]
    try:
        response = provider.groq_client(api_key).chat.completions.create(
            model=config.GROQ_MODEL, messages=build_chat_messages(history, message, facts),
            temperature=0.82, max_completion_tokens=1800)
        reply = (response.choices[0].message.content or "").strip()
    except Exception as exc:
        app.logger.warning("Chat provider unavailable (%s)", type(exc).__name__)
        return jsonify(error="Groq could not complete the request. Check the key, model and connection."), 502
    if not reply:
        return jsonify(error="Groq returned an empty reply. Try again.")
    unsupported = find_unsupported_claims(api_key, reply, user_messages, epoch)
    with sessions_lock:
        if sessions.get(session_id) is not session or session["turn"] != turn or config.echo_memory.generation() != epoch:
            raise MemoryConflict("The conversation or memory changed. Please send your question again.")
        session["history"].extend([{"role": "user", "content": message}, {"role": "assistant", "content": reply}])
        session["history"] = session["history"][-24:]
        session["user_messages"] = user_messages  # Untrimmed: older messages remain evidence for claim checks.
        session["turn"] += 1
        session["last_activity"] = datetime.now()
        cognition = session["cognition"] = build_visible_cognition(session, message)
        history_snapshot = list(session["history"])
        notice = take_context_notice(session)
    config.echo_memory.visit()
    schedule_background_cognition(api_key, history_snapshot, epoch)
    return jsonify(reply=reply, supplied_keys=[fact["key"] for fact in facts],
                   unsupported_claims=unsupported, cognition=cognition,
                   memory_status=config.echo_memory.get_public_status(), dream_status=echo_dreams.get_public_status(), **notice)


@app.route("/reset", methods=["POST"])
def reset():
    try:
        data = request.get_json(force=True)
    except:
        return jsonify({"error": "invalid json"}), 400
    if not isinstance(data, dict):
        return jsonify({"error": "Send a JSON object."}), 400
    session_id = data.get("session_id")
    if session_id:
        reset_session(session_id)
    return jsonify({"ok": True})

@app.route("/status", methods=["GET"])
def status():
    with sessions_lock:
        active = len(sessions)
    return jsonify({"status": "online", "active_sessions": active})

@app.route("/cognition", methods=["POST"])
def cognition():
    try:
        data = request.get_json(force=True)
    except Exception:
        return jsonify({"error": "invalid json"}), 400
    if not isinstance(data, dict):
        return jsonify({"error": "Send a JSON object."}), 400
    session_id = data.get("session_id")
    if not session_id:
        return jsonify({"error": "invalid request"}), 400
    session = get_or_create_session(session_id, config.echo_memory.generation())
    return jsonify(session.get("cognition") or build_visible_cognition(session, ""))


@app.route("/welcome", methods=["GET"])
def welcome():
    state = config.echo_memory.get_public_status()
    greeting = "Echo is ready."
    if state["last_seen"]:
        try:
            last = datetime.fromisoformat(state["last_seen"])
            days = (datetime.now(last.tzinfo) - last).days
        except ValueError:
            days = 0
        greeting = "Welcome back to Echo." if days < 1 else f"Welcome back. It has been {days} day{'s' if days != 1 else ''}."
    return jsonify({
        "message": greeting,
        "memory_status": state,
        "dream_status": echo_dreams.get_public_status(),
    })

@app.route("/memory-status", methods=["GET"])
def memory_status():
    return jsonify({
        "memory_status": config.echo_memory.get_public_status(),
        "dream_status": echo_dreams.get_public_status(),
    })

@app.route("/clear-local-memory", methods=["POST"])
def clear_local_memory():
    json_object()
    config.echo_memory.clear()
    with sessions_lock:
        # Drop the text but keep the entries, so open chats can be told that their context was reset.
        for session in sessions.values():
            session["context_reset"] = session["context_reset"] or bool(session["history"])
            session["history"] = []
            session["user_messages"] = []
            session["cleared"] = True
    return jsonify({
        "ok": True,
        "message": "Echo's local memory and dream notes were cleared.",
        "memory_status": config.echo_memory.get_public_status(),
        "dream_status": echo_dreams.get_public_status(),
    })

if __name__ == "__main__":
    print("ECHO running at http://localhost:5000")
    app.run(host="127.0.0.1", port=config.PORT, debug=False, threaded=True)
