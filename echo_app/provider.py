# SPDX-License-Identifier: Apache-2.0
"""The Groq client and its key format."""
import re

from echo_app.config import GROQ_BASE_URL


def groq_client(api_key, **options):
    from openai import OpenAI
    return OpenAI(api_key=api_key, base_url=GROQ_BASE_URL, **options)


def validate_api_key(key):
    return isinstance(key, str) and key.startswith("gsk_") and 20 <= len(key) <= 200 and re.match(r"^gsk_[A-Za-z0-9]+$", key)
