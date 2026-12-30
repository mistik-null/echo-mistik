"""Preview Echo policy. Context affects selection only, never stored evidence."""
import re
from sophrometis_light import Claim, Draft, GuardLimits, Limits, Mode, Request
from sophrometis_light.governor import route
from sophrometis_light.evidence import key_of
from echo_app.sl10_policy import hints

_PROFILES = {
    Mode.FAST: (256, 1, 1),
    Mode.NORMAL: (1000, 2, 2),
    Mode.DEEP: (1500, 4, 4),
}


def plan(message):
    mode = route(Request(message))
    if re.search(r"\b(?:verify|contradict\w*|conflict\w*|double.check|fact.check)\b", message, re.I):
        mode = Mode.DEEP
    tokens, checks, calls = _PROFILES[mode]
    return (mode, Limits(generation_tokens=tokens, remote_calls=1+calls),
            GuardLimits(candidates=checks, calls=calls))


def local_intent(message):
    # No generic substring triggers or inferred current GPS position.
    q = key_of(message).rstrip("?.!")
    return bool(re.fullmatch(
        r"(?:what should i wear (?:outside|when i go outside|for a walk)|"
        r"do i need (?:a coat|an umbrella)|what(?:'s| is) the weather (?:here|near me)|"
        r"(?:find|recommend|suggest) (?:a |an )?(?:cafe|park|museum|restaurants?|cafes|parks|museums) near me)"
        r"(?: (?:today|tomorrow|tonight|this morning|this evening))?", q))


def select(message, indexed, limits, history):
    q = key_of(message).rstrip("?.!")
    followup = q in {"and tomorrow", "what about tomorrow", "how about tonight", "and tonight"}
    indirect = local_intent(message) or bool(followup and history and local_intent(history[-1].user))
    if indirect:
        # Never combine local intent with arbitrary words in multi-word private keys.
        if "city" in indexed and not ({"current location", "current city"} & (set(indexed) | indexed.revoked)):
            city = indexed["city"]
            if len(city.key)+len(city.value) <= limits.fact_chars:
                return (city,)
        return ()
    # Do not expand an isolated word into every label that contains it.
    # Limit implicit associations to named categories and specific tasks.
    if (re.search(r"""["“”`]|(?:^|\s)'[^']+'""", q)
            or re.search(r"\b(?:translate|translation|rephrase|rewrite|quote|summarize|proofread)\b", q)):
        return ()
    tasks = {"city": "walk", "editor": "plugin", "pet": "toy",
             "language": "exercise", "drink": "pairing", "instrument": "case"}
    chosen = hints(message, indexed)
    for key, task in tasks.items():
        if re.search(r"\b" + key + r" " + task + r"s?\b", q):
            chosen.add(key)
    # Prefer the longest complete label following a first-person possessive.
    # A specific question about a custom field can use /recall locally.
    for m in re.finditer(r"\bmy ", q):
        tail = q[m.end():]
        parts = tail.split()[:40]
        for end in range(len(parts), 0, -1):
            label = " ".join(parts[:end]).rstrip(",.!?")
            if label in indexed or label in indexed.revoked:
                if label in tasks:
                    chosen.add(label)
                break
    if {"current location", "current city"} & (set(indexed) | indexed.revoked):
        chosen.discard("city")
    facts, used = [], 0
    for key in sorted(chosen):
        if key in indexed:
            f = indexed[key]
            cost = len(f.key) + len(f.value)
            if len(facts) < limits.fact_count and used + cost <= limits.fact_chars:
                facts.append(f)
                used += cost
    return tuple(facts)


def arbitrate(draft, inp):
    # Only lift a complete affirmative, present-tense assertion about an
    # already supplied single-valued field. Never search hidden records.
    for f in inp.facts:
        key = key_of(f.key)
        if key not in {"city", "editor", "pet", "drink", "language", "instrument"}:
            continue
        assertion = re.fullmatch(r"(?i:(?:I remember your|Your) "+re.escape(key)+r" is )"
                                 r"([\w'-]+(?: [\w'-]+){0,3})[.]?", draft.text.strip())
        if not assertion:
            continue
        value = assertion.group(1)
        if re.search(r"\b(?:not|no|or|and|but|probably|maybe|now|possibly|still|also|actually|perhaps)\b", value, re.I):
            continue
        update = re.fullmatch(r"(?i:my "+re.escape(key)+r" is )([^.!?\n]+)[.]?", inp.message.strip())
        if update and update.group(1) != f.value:
            # Leave a new self-report for the user to confirm explicitly.
            return Draft("Your message differs from the saved " + key +
                         ". I haven't changed it. Use /correct " + key + " = value to update it.")
        # "Your city is lovely" is descriptive. Only substitute conflicts
        # on narrow location/name forms. Other claims remain advisory.
        if value != f.value and (key not in {"city", "pet"} or not value.istitle()
                                 or not f.value.istitle() or value.casefold() == f.value.casefold()):
            continue
        return Draft("", (Claim(f.key, value),))
    return draft

def move_notice(message, store):
    # No automatic writes. Do not retain both locations as conversation evidence.
    move = re.fullmatch(r"I (?:just )?moved from ([^.!?\n]{1,80}) to ([^.!?\n]{1,80})[.]?", message, re.I)
    if not move:
        return None
    city = store.recall("city")
    if city and key_of(city["value"]) == key_of(move[1]) and key_of(move[1]) != key_of(move[2]):
        return ("Your saved city hasn't changed. To confirm the move, use "
                "/correct city = followed by the new city name.")
    return None
