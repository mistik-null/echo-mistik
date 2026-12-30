# SPDX-License-Identifier: Apache-2.0
"""Slash commands and natural-language memory requests, answered from the local store."""
import re

from echo_app import config
from echo_app.sessions import reset_session, said_in_chat
from mnema_light import MemoryInput


def known_key(label):
    """Find a current or forgotten key. Text that cannot be a key was never saved."""
    try:
        return config.echo_memory.lookup(label)
    except MemoryInput:
        return None


# Politeness around a request. A trailing "please" needs its comma here, because it could be part of a value.
POLITE = re.compile(r"(?:please,?\s+)?(?:(?:can|could) you\s+)?(?:please\s+)?(.+?)(?:,\s*please)?[\s.!?]*",
                    flags=re.IGNORECASE | re.DOTALL)
FORGET_IT = r"(?:[.!?,;]*\s+(?:please\s+)?forget it)?"

# Each group 1 holds "topic", or "topic <separator> value" for the operations that store one.
REQUESTS = tuple((re.compile(pattern, flags=re.IGNORECASE), operation, separator) for pattern, operation, separator in (
    (r"remember (?:that )?my (.+)", "/remember", r"\s+(?:is|are|was|were)\s+"),
    (r"(?:correct|update|change) my (.+)", "/correct", r"\s+to\s+"),
    (r"(?:correction\s*[:,;.–—-]?|i was wrong\s*[:,;.–—-]?)\s*my (.+?)(?: now)?", "/correct",
     r"\s+(?:is|are|was|were)(?:\s+now)?\s+"),
    (r"forget my (.+?)(?: please)?" + FORGET_IT, "/forget", None),
    (r"i (?:don['’]?t|do not) want you to remember my (.+?)(?: any ?more)?" + FORGET_IT, "/forget", None),
    (r"(?:do you remember|what do you remember about) my (.+)", "/recall", None),
))

# "Forget my last question" is about the conversation, even after "My last question was ...".
ABOUT_THE_CHAT = re.compile(r"(?:(?:last|previous|earlier|first|other) )?(?:questions?|messages?|requests?|mind)",
                            flags=re.IGNORECASE)


def parse_request(message):
    """Return (operation, [(topic, value), ...]) for a request in words, or None.
    "Change my trip to Rome to June" can be split in two places, so every split is returned, longest topic first.
    """
    text = POLITE.fullmatch(message.strip()).group(1)
    for pattern, operation, separator in REQUESTS:
        match = pattern.fullmatch(text)
        if not match:
            continue
        if separator is None:
            return operation, [(match.group(1), None)]
        body = match.group(1)
        splits = [(body[:m.start()], body[m.end():]) for m in re.finditer(separator, body, flags=re.IGNORECASE)]
        splits = [(topic, value) for topic, value in splits if topic and value]
        if splits:
            return operation, splits[::-1]
    return None


def forget_chat(operation, splits, session_id):
    """Drop the chat context when it holds a value that was never saved. Return the reply, or None."""
    for topic, value in splits:
        if ABOUT_THE_CHAT.fullmatch(topic) or not said_in_chat(session_id, topic):
            continue
        reset_session(session_id)
        for item in config.echo_memory.proposals():
            if item["label"].casefold() == topic.casefold():
                config.echo_memory.dismiss(item["id"])
        reply = (f"Nothing was saved about your {topic}, so there was nothing to {operation[1:]}. "
                 "Your earlier messages stay visible in this chat but are no longer sent to the model.")
        if value:
            reply += f" To save the new value, type /remember {topic} = {value}"
        return reply
    return None


def memory_reply(message, session_id):
    """Handle explicit local operations and exact-key questions without an API call."""
    command, _, rest = message.partition(" ")
    command = command.casefold()
    rest = rest.strip()
    # Only explicit memory requests are parsed as writes. General chat cannot edit the store.
    request = None if command.startswith("/") else parse_request(message)
    if request:
        command, splits = request
        topic, value = splits[-1]  # The shortest topic, unless a longer one is saved.
        if command != "/remember":
            known = [(row, split) for split in splits if (row := known_key(split[0]))]
            saved = [(row, split) for row, split in known if row["value"] is not None]
            if saved:
                topic, value = saved[0][1]
            else:
                # Without a saved value this is about the chat, a forgotten key or nothing the app knows.
                reply = None if command == "/recall" else forget_chat(command, splits, session_id)
                if reply is None and known:
                    reply = f"No confirmed memory for {known[0][0]['label']}."
                return reply
        rest = topic if value is None else f"{topic} = {value}"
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
