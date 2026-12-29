# SPDX-License-Identifier: Apache-2.0
"""The keyword estimate of mood and topic. No model is involved."""
import re
from datetime import datetime


def clamp01(value):
    try:
        return max(0.0, min(1.0, float(value)))
    except Exception:
        return 0.0


def tokenize(text):
    return set(re.findall(r"[^\W_]+", text))


def build_visible_cognition(session, latest_message):
    """Estimate mood and topic for the side panel by counting keywords in recent messages.
    The model does not produce this estimate and it does not affect replies.
    """
    history = session.get("history", [])
    text = (latest_message or "").lower()
    combined = " ".join(
        m.get("content", "") for m in history[-8:] if isinstance(m.get("content", ""), str)
    ).lower()
    words_in_text = tokenize(text)
    words_in_combined = tokenize(combined) | words_in_text

    emotion_words = {
        "sad": ["sad", "tired", "alone", "lonely", "hurt", "depressed", "lost", "empty"],
        "angry": ["angry", "mad", "furious", "hate", "annoyed", "frustrated"],
        "curious": ["why", "how", "what", "explain", "think", "idea", "possible"],
        "urgent": ["now", "urgent", "quick", "fix", "broken", "error", "nothing", "please"]
    }
    scores = {}
    for name, words in emotion_words.items():
        scores[name] = min(1.0, len(words_in_combined.intersection(words)) / 3.0)

    if words_in_text & {"fix", "code", "file", "error", "apply", "change", "delete", "add"}:
        mode = "practical repair"
    elif scores["sad"] > 0.2:
        mode = "soft emotional presence"
    elif scores["curious"] > 0.2:
        mode = "reflective explanation"
    else:
        mode = "quiet attention"

    emotional_momentum = {
        "warmth": round(clamp01(0.55 + scores["sad"] * 0.20 + scores["curious"] * 0.08), 2),
        "concern": round(clamp01(0.16 + scores["sad"] * 0.45 + scores["urgent"] * 0.22), 2),
        "curiosity": round(clamp01(0.35 + scores["curious"] * 0.35), 2),
        "focus": round(clamp01(0.50 + scores["urgent"] * 0.30 + (0.20 if mode == "practical repair" else 0)), 2),
    }

    narrative_threads = []
    if words_in_combined & {"echo", "voice"}:
        narrative_threads.append("building Echo's identity and presence")
    if words_in_combined & {"code", "file", "panel", "window", "fix"}:
        narrative_threads.append("turning the companion into working software")

    return {
        "mode": mode,
        "emotional_momentum": emotional_momentum,
        "narrative_threads": narrative_threads,
        "updated_at": datetime.now().strftime("%H:%M:%S"),
    }
