# SPDX-License-Identifier: Apache-2.0
"""Slash commands and natural-language memory requests, answered from the local store."""
import re

from echo_app import config
from mnema_light import MemoryInput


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
