# SPDX-License-Identifier: Apache-2.0
# Modified for the optional Sophrometis Light preview.
"""The Flask app: request checks, error replies and routes."""
import os
import re
import sqlite3
from datetime import datetime
from html import escape
from pathlib import Path

from flask import Flask, Response, jsonify, request

from echo_app import config, provider
from echo_app.background import echo_dreams, schedule_background_cognition
from echo_app.claims import find_unsupported_claims
from echo_app.commands import memory_reply
from echo_app.estimate import build_visible_cognition
from echo_app.prompts import build_chat_messages
from echo_app.sessions import (check_rate_limit, clear_histories, get_or_create_session, reset_session, save_turn,
                               sessions, sessions_lock, take_context_notice)
from mnema_light import MemoryConflict, MemoryInput, MemoryMissing


def web_file(name):
    return Path(__file__).with_name("web").joinpath(name).read_text(encoding="utf-8")


CHAT_PAGE = (web_file("chat.html").replace("__ECHO_CSS__", web_file("chat.css"))
             .replace("__ECHO_JS__", web_file("chat.js")))
FACE_SVG = web_file("face.svg")

# Named after echo.py and rooted in its folder, whichever module creates it.
app = Flask("echo", root_path=config.BASE_DIR)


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
    local = memory_reply(message, session_id)
    if local is None and config.SL08:
        from echo_app.sl11 import move_notice
        local = move_notice(message, config.echo_memory)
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

    if config.SL08:
        from echo_app.sl08 import respond
        return respond(session_id, message, api_key)

    epoch, facts = config.echo_memory.snapshot(message, budget=config.CHAT_FACT_BUDGET)
    session = get_or_create_session(session_id, epoch)
    with sessions_lock:
        history = list(session["history"])
        user_messages = session["user_messages"] + [message]
        turn = session["turn"]
    messages = build_chat_messages(history, message, facts)
    try:
        response = provider.groq_client(api_key).chat.completions.create(
            model=config.GROQ_MODEL, messages=messages, temperature=0.82, max_completion_tokens=1800)
        reply = (response.choices[0].message.content or "").strip()
    except Exception as exc:
        app.logger.warning("Chat provider unavailable (%s)", type(exc).__name__)
        limit = provider.daily_limit_message(exc)
        if limit:
            return jsonify(error=limit), 429
        return jsonify(error="Groq could not complete the request. Check the key, model and connection."), 502
    if not reply:
        return jsonify(error="Groq returned an empty reply. Try again.")
    unsupported = find_unsupported_claims(api_key, reply, user_messages, epoch)
    cognition, history_snapshot, notice = save_turn(session_id, session, turn, epoch, user_messages, reply)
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
    if config.SL08 and (not isinstance(session_id, str) or not 1 <= len(session_id) <= 200):
        raise MemoryInput("Invalid session.")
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
    clear_histories()
    if config.SL08:
        from echo_app.sl08 import context
        context.clear_all()
    return jsonify({
        "ok": True,
        "message": "Echo's local memory and dream notes were cleared.",
        "memory_status": config.echo_memory.get_public_status(),
        "dream_status": echo_dreams.get_public_status(),
    })
