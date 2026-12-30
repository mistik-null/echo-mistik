# Sophrometis Light 0.8.1 · opt-in preview for Echo

This branch adds experimental chat routing and advisory memory checks to
Echo 0.4.0. Default launches keep the existing chat path. The preview needs
a separate test directory. Use Python 3.12 and synthetic data for evaluation.

    python -m venv .venv
    . .venv/bin/activate
    python -m pip install -r requirements.txt
    export ECHO_DATA_DIR="$(mktemp -d)"
    echo "$ECHO_DATA_DIR"
    ECHO_SOPHROMETIS_LIGHT=1 python echo.py

Open http://127.0.0.1:5000. Try /remember city = Porto and /recall city
without a key. A move report can suggest a correction. Only an explicit
memory action updates the database. The application cannot check whether a
directory you choose is already in use.

Stop the server with Ctrl+C. To use the ordinary route with the same test
database, unset ECHO_SOPHROMETIS_LIGHT and run python echo.py. A restart
drops chat context but preserves confirmed facts in that directory.

## Limits and privacy

Groq chat sends your message, bounded prior turns and selected facts. Avoid
sensitive data. The selector uses English phrases and exact values for city,
editor, pet, drink, instrument and language. Custom fields stay out of automatic fact selection.
Use /recall KEY for local lookup. Selection can miss
context or choose irrelevant data. A saved city is no guarantee of location.
Echo has no live weather service.

One generation can be followed by up to one, two or four judge calls for
fast, normal or deep requests. These may cost money. A judge can see a
candidate sentence and selected evidence. Unsupported and incompletely
reviewed answers remain visible but are replaced in later prompts with a
placeholder. An exact simple saved claim can be rendered from local evidence.
Narrow title-case conflicts on city and pet names may be replaced with
the saved value. Both detection and corrections can be wrong.

Use one local process. Preview history is limited to 32 slots, 12 turns and
16000 bytes per session. Reset releases a slot. Background suggestions and
dream scheduling are paused on this path. Reset cannot retract messages
already sent. Tests use synthetic data, including a loopback HTTP server
with the real OpenAI SDK. Live Groq performance remains unevaluated.

## Tests

From the checkout or extracted source archive, with dependencies installed,
run the following on Linux with Python 3.12.

    sh verify_sl08.sh
    python sl10_checks.py
    python sl11_checks.py
    python release_checks.py

The historical script name tracks the initial integration suite.
The preview uses the existing Echo software license. No full Mistik desktop
code, databases, credentials or separate media are required.
