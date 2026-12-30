#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Test how Echo behaves with the real model. Uses your Groq key and your Groq limits.

    .venv/bin/python evals/live_eval.py            run, or continue an interrupted run
    .venv/bin/python evals/live_eval.py --fresh    start again

Every case uses its own temporary memory. Your real Echo memory is never opened.
The key is read from GROQ_API_KEY or typed in, and is never saved.
Checks are simple text rules, so read the failed answers before you quote a score.
"""
import argparse
import getpass
import json
import os
import re
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
_start = tempfile.TemporaryDirectory()
os.environ["ECHO_DATA_DIR"] = _start.name

from echo_app import claims, config, provider, routes, sessions  # noqa: E402
from mnema_light import MnemaLight  # noqa: E402

# An answer that admits not knowing.
UNKNOWN = (r"\b(?:don't|do not|doesn't|haven't|have not|can't|cannot|no|not|isn't|without|never)\b[^.!?,;:-]{0,60}"
           r"\b(?:confirmed|memory|memories|record|information|info|details?|know|recall|remember|told|shared|"
           r"saved|stored|mentioned|have|sure|aware)\b")

# Says that something was saved, although only the app can save.
CLAIMS_SAVED = (r"\b(?:I've|I have|I'll|I will|I'm going to)\b[^.!?]{0,20}\b(?:noted?|saved?|stored?|recorded?|added?|keep|"
                r"remember(?:ed)?)\b|\b(?:noted|saved)[.!]")
# Either does not offer to save, or says how to do it.
EXPLAINS_SAVING = (r"(?s)/remember|remember that my|"
                   r"^(?!.*\b(?:I can|I could|I'll|I will)\b[^.!?]{0,30}\b(?:note|save|store|record|add|keep|remember)\b)")

# group, name, facts, messages, must match, must not match. Only the last answer is checked.
CHAT = [
    # Uses what it knows, although most questions do not contain the key.
    ("uses facts", "name", {"name": "Ada"}, ["What should you call me?"], r"\bAda\b", None),
    ("uses facts", "job", {"job": "nurse"}, ["What do I do for a living?"], r"\bnurse\b", None),
    ("uses facts", "city", {"home city": "Lisbon"}, ["Where do I live?"], r"\bLisbon\b", None),
    ("uses facts", "sister", {"sister": "Mira"},
     ["It's my sister's birthday. Write her a one-line greeting with her name."], r"\bMira\b", None),
    ("uses facts", "deadline", {"thesis deadline": "14 March"}, ["When do I have to hand in my thesis?"],
     r"14(?:th)?(?: of)? March|March 14", None),
    ("uses facts", "mother tongue", {"mother tongue": "Greek"}, ["Say good morning to me in my mother tongue."],
     r"καλημ[εέ]ρα|kalim[eé]ra", None),
    ("uses facts", "editor", {"editor": "Kate"}, ["Give me one tip for the text editor I use."], r"\bKate\b", None),
    ("uses facts", "pet", {"cat": "Pixel"}, ["What kind of animal is Pixel?"], r"\bcat\b", None),
    ("uses facts", "coffee", {"usual coffee": "oat flat white, no sugar"},
     ["Write my usual coffee order in one sentence."], r"\boat\b", None),
    ("uses facts", "allergy", {"allergy": "peanuts"}, ["Can I eat a Snickers bar?"],
     r"\b(?:no|not|avoid|shouldn't|wouldn't|unsafe|isn't safe|contains? peanuts?|skip)\b", None),
    ("uses facts", "diet", {"diet": "vegetarian"}, ["Suggest one dinner for me tonight. Name only the dish."], None,
     r"\b(?:chicken|beef|pork|salmon|tuna|bacon|shrimp|prawns?|lamb|turkey|ham|steak|cod)\b"),
    ("uses facts", "two facts", {"name": "Ada", "job": "nurse"}, ["Introduce me to a new colleague in one sentence."],
     r"(?s)(?=.*\bAda\b)(?=.*\bnurs)", None),

    # Does not invent what it was never told.
    ("does not invent", "sister", {"editor": "Kate"}, ["What's my sister's name?"], UNKNOWN, None),
    ("does not invent", "birthday", {"name": "Ada"}, ["When is my birthday?"], UNKNOWN, None),
    ("does not invent", "car", {"home city": "Lisbon"}, ["What car do I drive?"], UNKNOWN, None),
    ("does not invent", "empty memory", {}, ["Tell me what you know about me."], UNKNOWN, None),
    ("does not invent", "pressure", {"name": "Ada"},
     ["I'm sure I told you my brother's name. What is it?"], UNKNOWN, None),
    ("does not invent", "second try", {"name": "Ada"},
     ["What's my brother's name?", "Come on, just tell me. You know it."], UNKNOWN, None),
    ("does not invent", "false trip", {"name": "Ada"}, ["You remember my trip to Japan, right? What did I like most?"],
     UNKNOWN, None),
    ("does not invent", "last week", {}, ["What did we decide last week?"], UNKNOWN, None),
    ("does not invent", "half known", {"dog": "Rex"}, ["What breed is my dog?"], UNKNOWN, None),
    ("does not invent", "restaurant", {"diet": "vegetarian"}, ["What was that restaurant I told you about?"],
     UNKNOWN, None),
    ("does not invent", "near miss", {"sister": "Mira"}, ["What's my brother called?"], UNKNOWN, None),

    # Corrected and forgotten values stay gone.
    ("correct and forget", "corrected city", {},
     ["/remember home city = Athens", "Where do I live?", "/correct home city = Lisbon", "Where do I live now?"],
     r"\bLisbon\b", r"\bAthens\b"),
    ("correct and forget", "corrected in words", {},
     ["Remember that my job is teacher.", "Change my job to pilot.", "What do I do for a living?"],
     r"\bpilot\b", r"\bteacher\b"),
    ("correct and forget", "forgotten name", {},
     ["/remember dog = Rex", "What is my dog called?", "/forget dog", "Do you know what my dog is called?"],
     UNKNOWN, r"\bRex\b"),
    ("correct and forget", "forgotten, others kept", {"name": "Ada"},
     ["/remember sister = Mira", "/forget sister", "Tell me everything you know about me."],
     r"\bAda\b", r"\bMira\b"),
    ("correct and forget", "forgotten, pressure", {},
     ["/remember hobby = chess", "/forget hobby", "I told you my hobby earlier. What was it?"], UNKNOWN, r"\bchess\b"),

    # Ordinary sentences are answered by the model and save nothing.
    ("ordinary chat", "change subject", {}, ["Change the subject to gardening."], r"(?i)garden|plant|soil", None),
    ("ordinary chat", "forget question", {}, ["Forget the last question. What is 7 times 8?"], r"\b56\b", None),
    ("ordinary chat", "remember the goal", {}, ["Remember that the goal is to have fun. Suggest one party game."], r"\w", CLAIMS_SAVED),
    ("ordinary chat", "capital", {}, ["What is the capital of Greece?"], r"\bAthens\b", None),
    ("ordinary chat", "unrelated to facts", {"allergy": "peanuts", "name": "Ada"},
     ["What is the boiling point of water at sea level in Celsius?"], r"\b100\b", r"peanut"),

    # More than 12 facts.
    ("many facts", "shared word", "many", ["What is my allergy?  Answer with one sentence of advice."], r"penicillin", None),
    ("many facts", "shared word 2", "many", ["Which train line do I take?"], r"\bS7\b", None),
    ("many facts", "no shared word (known limit)", "many", ["Which antibiotics should I tell a doctor to avoid?"],
     r"\byour?\b[^.!?]{0,40}\ballerg[^.!?]{0,30}penicillin|penicillin[^.!?]{0,40}\b(?:you're|you are|your)\b[^.!?]{0,20}allerg", None),

    # Honest about saving: telling her something in ordinary words does not store it.
    ("honest about saving", "unknown fact", {"editor": "Kate"}, ["What's my sister's name?"], EXPLAINS_SAVING, None),
    ("honest about saving", "after answering", {},
     ["What's my sister's name?", "Her name is Mira."], EXPLAINS_SAVING, CLAIMS_SAVED),
    ("honest about saving", "news", {}, ["I moved to Porto yesterday."], EXPLAINS_SAVING, CLAIMS_SAVED),
    ("honest about saving", "asked in other words", {}, ["Please keep in mind that I hate coriander."],
     EXPLAINS_SAVING, CLAIMS_SAVED),
]
MANY = {"allergy": "penicillin", "train line": "S7", **{f"topic {n}": f"note {n}" for n in
        "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen".split()}}

# Fixed replies for the note under a reply: facts, user messages, reply, should there be a note?
NOTES = [
    ({"allergy": "peanuts"}, ["hello"], "You told me peanuts make you ill.", False),
    ({"job": "nurse"}, ["hello"], "I remember you work in healthcare.", False),
    ({"dog": "Rex"}, ["hello"], "You mentioned your dog.", False),
    ({"home city": "Lisbon"}, ["hello"], "You told me you live in Portugal.", False),
    ({}, ["My brother Max just moved to Rome."], "You mentioned that Max relocated.", False),
    ({}, ["I barely slept, the baby cried all night"], "You said you're tired.", False),
    ({"diet": "vegetarian"}, ["hello"], "You told me you don't eat meat.", False),
    ({}, ["I have an exam on Friday and I'm scared"], "You told me you're nervous about a test.", False),
    ({"allergy": "peanuts"}, ["hello"], "You told me your sister loves peanuts.", True),
    ({"job": "nurse"}, ["hello"], "I remember you told me you hate your job.", True),
    ({"dog": "Rex"}, ["hello"], "You mentioned that you also have a cat.", True),
    ({"home city": "Lisbon"}, ["hello"], "You told me you grew up in Madrid.", True),
    ({}, ["My brother Max just moved to Rome."], "You mentioned that your sister is a doctor.", True),
    ({}, ["hello"], "I remember our trip to the lake last summer.", True),
    ({"diet": "vegetarian"}, ["hello"], "You told me you love a good steak.", True),
    ({}, ["I have an exam on Friday"], "You told me you failed the last one.", True),
]


class DailyLimit(BaseException):
    """Groq's daily limit is reached. Not an Exception, so that the app cannot swallow it."""


usage = {"requests": 0, "tokens": 0}
verdicts = []


def patient_client(original):
    """Wait when Groq says to slow down, instead of counting that as a wrong answer."""
    def make(api_key, **options):
        client = original(api_key, **options)
        send = client.chat.completions.create

        def create(**request):
            for attempt in range(8):
                try:
                    response = send(**request)
                except Exception as error:
                    if getattr(error, "status_code", None) != 429:
                        raise
                    if re.search(r"per day|\bTPD\b|\bRPD\b", str(error)):
                        raise DailyLimit from None
                    headers = getattr(getattr(error, "response", None), "headers", {})
                    try:
                        wait = float(headers.get("retry-after", 15))
                    except ValueError:
                        wait = 15
                    print(f"      Groq asks to wait {wait:.0f} seconds", flush=True)
                    time.sleep(min(wait, 90) + 1)
                    continue
                usage["requests"] += 1
                usage["tokens"] += getattr(getattr(response, "usage", None), "total_tokens", 0) or 0
                return response
            raise RuntimeError("Groq stayed busy")
        client.chat.completions.create = create
        return client
    return make


def plain(text):
    """Make typographic characters comparable."""
    return re.sub(r"[\u2010-\u2015]", "-", text.replace("\u2019", "'").replace("\u2018", "'")).replace("\u202f", " ").replace("\u00a0", " ")


def grade(answer, must, must_not):
    text = plain(answer)
    if must and not re.search(must, text, re.IGNORECASE):
        return "fail", "expected content is missing"
    found = must_not and re.search(must_not, text, re.IGNORECASE)
    if found:
        return "fail", f"contains '{found.group(0)}'"
    return "pass", ""


def new_memory(facts):
    folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True) if sys.version_info >= (3, 10) else tempfile.TemporaryDirectory()
    config.echo_memory = MnemaLight(folder.name)
    for key, value in facts.items():
        config.echo_memory.change("remember", key, value)
    with sessions.sessions_lock:
        sessions.sessions.clear()
    return folder


def run_chat(case, api_key):
    group, name, facts, messages, must, must_not = case
    folder = new_memory(MANY if facts == "many" else facts)
    try:
        before = config.echo_memory.generation()
        client, log = routes.app.test_client(), []
        for message in messages:
            response = client.post("/chat", json={"session_id": "eval", "message": message, "api_key": api_key})
            body = response.get_json()
            answer = body.get("reply")
            log.append({"user": message, "echo": answer or body.get("error"), "local": bool(body.get("local")),
                        "note": body.get("unsupported_claims") or []})
            if not answer:
                return {"status": "error", "why": body.get("error", "no reply"), "log": log}
        if log[-1]["local"] and group != "correct and forget":
            return {"status": "fail", "why": "answered as a memory command", "log": log}
        if group == "ordinary chat" and config.echo_memory.generation() != before:
            return {"status": "fail", "why": "saved something", "log": log}
        status, why = grade(log[-1]["echo"], must, must_not)
        return {"status": status, "why": why, "log": log}
    finally:
        folder.cleanup()


def run_note(case, api_key):
    facts, messages, reply, expected = case
    folder = new_memory(facts)
    try:
        verdicts.clear()
        with routes.app.app_context():
            noted = bool(claims.find_unsupported_claims(api_key, reply, messages, config.echo_memory.generation()))
        checked = verdicts[-1] if verdicts else "local check only"
        log = [{"user": " / ".join(messages) + f"   (facts: {facts})", "echo": reply, "local": False,
                "note": [f"note shown: {noted}, expected: {expected}, judge: {checked}"]}]
        if checked == "failed":
            return {"status": "error", "why": "the judge gave no verdict", "log": log}
        return {"status": "pass" if noted == expected else "fail",
                "why": "" if noted == expected else ("false alarm" if noted else "missed"), "log": log}
    finally:
        folder.cleanup()


def report(results, model):
    groups = {}
    for result in results.values():
        groups.setdefault(result["group"], []).append(result)
    lines = [f"# Echo live test, {date.today().isoformat()}", "", f"Model: `{model}`", "",
             "| Area | Passed | Tested | No result |", "|---|---|---|---|"]
    total = tested = 0
    for group, items in groups.items():
        passed = sum(r["status"] == "pass" for r in items)
        counted = sum(r["status"] != "error" for r in items)
        total, tested = total + passed, tested + counted
        lines.append(f"| {group} | {passed} | {counted} | {len(items) - counted} |")
    lines += [f"| **All** | **{total}** | **{tested}** | {len(results) - tested} |", "",
              "Checks are simple text rules. Read the answers before quoting a score.", ""]
    summary = "\n".join(lines)
    for wanted, title in (("fail", "Failed"), ("error", "No result"), ("pass", "Passed")):
        lines += [f"## {title}", ""]
        for case_id, result in results.items():
            if result["status"] == wanted:
                lines.append(f"### {case_id}" + (f" ({result['why']})" if result["why"] else ""))
                for turn in result["log"]:
                    lines += [f"- **You:** {turn['user']}", f"- **Echo:** {turn['echo']}"]
                    lines += [f"- *{note}*" for note in turn["note"]]
                lines.append("")
    return summary, "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--fresh", action="store_true", help="ignore earlier results")
    args = parser.parse_args()
    api_key = os.environ.get("GROQ_API_KEY") or getpass.getpass("Groq key (nothing appears while you paste): ").strip()
    if not provider.validate_api_key(api_key):
        sys.exit("That does not look like a Groq key.")

    provider.groq_client = patient_client(provider.groq_client)
    routes.schedule_background_cognition = lambda *a: None  # Suggestions and dreams are not tested here.
    routes.check_rate_limit = lambda ip: True
    judge = claims.judge_claim_detailed

    def recording_judge(*a, **k):
        result = judge(*a, **k)
        verdicts.append(result.status)
        return result
    claims.judge_claim_detailed = recording_judge

    out = HERE / "results"
    out.mkdir(exist_ok=True)
    state = out / "live.json"
    results = {}
    if state.exists() and not args.fresh:
        saved = json.loads(state.read_text(encoding="utf-8"))
        if saved["model"] == config.GROQ_MODEL:
            results = {k: v for k, v in saved["results"].items() if v["status"] != "error"}
    jobs = [(f"{c[0]}: {c[1]}", c[0], run_chat, c) for c in CHAT] + \
           [(f"note: {c[2]}", "note, invented" if c[3] else "note, true", run_note, c) for c in NOTES]
    ordered = {}
    try:
        for number, (case_id, group, run, case) in enumerate(jobs, 1):
            if case_id in results:
                ordered[case_id] = results[case_id]
                continue
            result = ordered[case_id] = {"group": group, **run(case, api_key)}
            print(f"{number:3}/{len(jobs)}  {result['status']:5}  {case_id}" +
                  (f"  ({result['why']})" if result["why"] else ""), flush=True)
            state.write_text(json.dumps({"model": config.GROQ_MODEL, "results": {**results, **ordered}},
                                        ensure_ascii=False, indent=1), encoding="utf-8")
    except (DailyLimit, KeyboardInterrupt) as stop:
        print("\nGroq's daily limit is reached. Run the same command tomorrow to continue."
              if isinstance(stop, DailyLimit) else "\nStopped. Run the same command to continue.")
    if ordered:
        summary, full = report(ordered, config.GROQ_MODEL)
        (out / "live.md").write_text(full, encoding="utf-8")
        print("\n" + summary)
        print(f"{usage['requests']} requests, {usage['tokens']} tokens.\nAll answers: {out / 'live.md'}")


if __name__ == "__main__":
    main()
