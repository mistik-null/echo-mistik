# SPDX-License-Identifier: Apache-2.0
"""The Groq client, its key format and its daily limit."""
import math
import re

from echo_app.config import GROQ_BASE_URL


def groq_client(api_key, **options):
    from openai import OpenAI
    return OpenAI(api_key=api_key, base_url=GROQ_BASE_URL, **options)


def daily_limit_message(error):
    """Explain a reached daily token limit, or return None for any other error.
    Groq's own text is not passed on, because it names the organization.
    """
    text = str(error)
    if getattr(error, "status_code", None) != 429 or not re.search(r"tokens per day|\bTPD\b", text):
        return None
    message = "Groq's daily token limit for your key is reached, so Echo cannot chat right now. "
    seconds = retry_seconds(error, text)
    if seconds is None:
        message += "Groq did not say when to try again."
    else:
        message += f"Try again in about {spell_duration(seconds)}."
    return message + " Memory commands still work."


def retry_seconds(error, text):
    header = getattr(getattr(error, "response", None), "headers", {}).get("retry-after", "")
    if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", header):
        return float(header)
    wait = re.search(r"try again in ((?:[0-9.]+(?:ms|d|h|m|s))+)", text)
    if not wait:
        return None
    units = {"d": 86400, "h": 3600, "m": 60, "s": 1, "ms": 0.001}
    return sum(float(number) * units[unit]
               for number, unit in re.findall(r"([0-9]+(?:\.[0-9]+)?)(ms|d|h|m|s)", wait.group(1)))


def spell_duration(seconds):
    hours, minutes = divmod(max(1, math.ceil(seconds / 60)), 60)  # Rounded up, so that nobody retries too early.
    parts = [f"{count} {unit}{'s' if count != 1 else ''}" for count, unit in ((hours, "hour"), (minutes, "minute")) if count]
    return " ".join(parts)


def validate_api_key(key):
    return isinstance(key, str) and key.startswith("gsk_") and 20 <= len(key) <= 200 and re.match(r"^gsk_[A-Za-z0-9]+$", key)
