# SPDX-License-Identifier: Apache-2.0
"""Work done after a reply: memory suggestions and the dream journal."""
import json
import threading
import time

from echo_app import config, provider

background_cognition_lock = threading.Lock()
last_background_cognition = 0.0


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
