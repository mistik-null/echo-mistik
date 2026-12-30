"""Preview English retrieval hints and advisory checks. No memory writes."""
from collections import Counter
import re
from mistikguard.memory_audit import detect_memory_claims
from sophrometis_light import MistikguardVerifier, VerificationReport
from sophrometis_light.evidence import key_of

# Only these labels can be selected by an indirect cue. Never infer a
# relationship just because a value occurs in a prompt.
CUES = {
    "city": ("where i live", "where do i live", "where am i based"),
    "drink": ("which beverage", "my beverage", "my preferred beverage"),
    "editor": ("my text editing app", "my code editing app"),
    "language": ("my preferred tongue", "my preferred spoken language"),
}
VALUE_CUES = {
    "editor": {"plugin", "plugins", "extension", "extensions", "keybindings"},
    "pet": {"toy", "toys", "leash", "collar", "treats"},
    "city": {"walk", "sights", "sightseeing"},
    "instrument": {"tuning", "strings", "case"},
}


def hints(message, indexed):
    text = " " + " ".join(re.findall(r"\w+", key_of(message))) + " "
    words = set(text.split())
    keys = set(indexed) | indexed.revoked
    result = set()
    for key, phrases in CUES.items():
        if key in indexed and any(" "+p+" " in text and p not in keys for p in phrases):
            result.add(key)
    matches = {}
    for key, cues in VALUE_CUES.items():
        if key not in indexed or not words.intersection(cues):
            continue
        value = indexed[key].value
        if not (3 <= len(value) <= 64 and re.fullmatch(r"[^\W\d_]+(?: [^\W\d_]+)*", value)):
            continue
        if re.search(r"(?<!\w)" + re.escape(value) + r"(?!\w)", message):
            matches[key] = key_of(value)
    if matches:
        counts = Counter(key_of(f.value) for f in indexed.values())
        result.update(k for k, v in matches.items() if counts[v] == 1 and v not in keys)
    return result


def detect(text):
    found = list(detect_memory_claims(text))
    for segment in re.split(r"(?<=[.!?])\s+|\n+", text):
        s = segment.strip()
        if re.match(r"Your (?:answer|question|code|request|example|draft|file|idea|argument|calculation|solution|prompt)\b", s, re.I):
            continue
        if re.fullmatch(r"Your (?:[\w'-]+ ){1,5}(?:is|are|was|were) [^.!?\n]+[.!]?", s, re.I):
            if not any(s.rstrip(".!") in sentence for _, sentence in found):
                found.append(("personal_statement", s))
    return found


class EchoVerifier(MistikguardVerifier):
    def __init__(self, client, model, limits=None, recall=None):
        self.recall = recall
        super().__init__(client, model, limits=limits, detector=detect)

    def verify_with_budget(self, text, facts, message, is_current, budget):
        # A single complete self-report can support a direct restatement.
        # Preserve case and reject questions, partial matches and appended claims.
        match = re.fullmatch(r"My ([\w'-]+(?: [\w'-]+){0,3}) (is|are) ([\w'-]+(?: [\w'-]+){0,4})[.]?", message.strip())
        if match and is_current():
            subject, verb, value = match.groups()
            expected = f"{subject} {verb} {value}"
            if text.strip().removesuffix(".") in ("Your "+expected, "I remember your "+expected):
                # Check unsupplied fields locally without sending their values.
                saved = self.recall(subject) if self.recall else None
                if saved and saved["value"] != value:
                    return VerificationReport(detected=1, unknown=1)
                if not any(key_of(f.key) == key_of(subject) and f.value != value for f in facts):
                    return VerificationReport(detected=1, supported=1, local_supported=1)
        return super().verify_with_budget(text, facts, message, is_current, budget)
