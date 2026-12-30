# Echo · a public companion from the Mistik project

[![Code license: Apache 2.0](https://img.shields.io/badge/code-Apache%202.0-17665c)](LICENSE)
[![Release notes](https://img.shields.io/badge/release-v0.4.0-574282)](CHANGELOG.md)

Echo is a small Python web app for chatting with a companion that remembers information between sessions. In version 0.4.0, **Mnema Light** stores the facts you confirm in a local SQLite database. You can ask Echo what it remembers, correct an answer and forget a fact from the same chat. Groq handles ordinary conversation.

<p align="center"><img src="assets/echo-demo.gif" width="760" alt="Echo is asked to invent a memory and the app notes that nothing supports it. Then a fact is saved, corrected, recalled and forgotten."></p>
<p align="center"><sub>Asked to invent a memory, Echo does. The app notes that nothing supports it. Recorded in the real app, replaying a reply from an earlier Groq session.</sub></p>

## Optional Sophrometis Light preview

The [preview guide](SOPHROMETIS.md) covers setup, memory selection, provider costs, tests and rollback. This feature is off by default.

## License

The [Apache License 2.0](LICENSE) covers Echo and Mnema Light, including the SQLite implementation in `mnema_light.py`, the memory dashboard and their tests. The [NOTICE](NOTICE) credits the original project.

The original portraits, GIF, files in `assets/` and PDF reports in the repository retain their [PolyForm Noncommercial license](LICENSE-MEDIA.txt). The code-only ZIP uses Echo’s built-in SVG portrait. See the [licensing guide](COMMERCIAL-LICENSING.md) for the scope of each license.

## Run Echo

Use Python 3.9 or later. Clone Echo or extract its source ZIP, then open a terminal in the project folder.

    git clone https://github.com/mistik-null/echo-mistik.git
    cd echo-mistik

On Linux Mint or macOS run

    python3 -m venv .venv
    .venv/bin/python -m pip install -r requirements.txt
    .venv/bin/python echo.py

On Windows run

    py -m venv .venv
    .venv\Scripts\python -m pip install -r requirements.txt
    .venv\Scripts\python echo.py

Open <http://127.0.0.1:5000>. Choose **Manage memories** or type a memory command directly into chat. Memory controls work without a Groq key. Ordinary conversation uses the key you enter in the browser. The default Groq model is **openai/gpt-oss-120b**. You can set **ECHO_GROQ_MODEL** to a compatible chat model before starting Echo.

[Installation and troubleshooting](https://github.com/mistik-null/echo-mistik/blob/main/installation) · [Get a Groq key](https://console.groq.com/keys)

## Try a correction

1. Type **/remember editor = Vim**.
2. Type **/correct editor = Kate**.
3. Restart Echo and type **/recall editor**. The result is **editor = Kate**.
4. Type **/forget editor** and ask again. Echo reports that it has no confirmed memory for that key.

**/memories** lists all current entries. Echo also understands explicit phrases such as “Remember that my editor is Vim”, “Update my editor to Kate”, “What is my editor?” and “Forget my editor”. These phrases must say “my”. Sentences about “the” or “our” something go to the model as ordinary chat, and so do requests about a key that was never saved. The one exception is a forget request about something you mentioned in this chat, described below. Use the same key for the same topic. Different keys can represent different meanings. The store does not try to reconcile arbitrary paraphrases automatically.

You can also ask in these ways, with or without “please”, “can you” or “could you”, and with a final “.”, “!” or “?”

- **Remember:** “Remember that my trip was in May”
- **Correct:** “Correction: my editor is Kate now”, “I was wrong, my editor is Kate”, “Change my editor to Kate”
- **Forget:** “I don’t want you to remember my editor any more”, also followed by “Forget it.”

The request must be the whole message. “Forget my editor, let’s talk about music” goes to the model and changes nothing.

If you ask Echo to forget something that was never saved, but you wrote “my \<topic\> is …” with the same topic earlier in this chat, the app clears the chat context and any suggestion with that name. It tells you that nothing was saved and that the earlier messages are no longer sent to the model. The whole earlier chat is cleared, not just that value. “I live on Elm Street” is not recognised as a statement about “my street”. A correction of something that was never saved, such as “Change my essay to a shorter version”, is ordinary chat and clears nothing.

## How decisions work

- **Remember** creates a key. Saving the same value again is safe. A different value for an active key requires **Correct**.
- A correction commits one replacement in SQLite. The dashboard checks the revision you edited, so a second open tab cannot silently overwrite a newer decision.
- Forgetting clears the stored value and keeps a key tombstone. Explicitly remembering the key again restores it. A suggested fact cannot restore a forgotten key.
- History records the action, source, time and preceding revision. It omits previous values.
- Ordinary chat saves no facts, and Echo cannot save, correct or delete one herself. To save a fact, type “Remember that my \<topic\> is \<value\>” or **/remember \<topic\> = \<value\>**. The system prompt tells Echo never to claim that she noted or saved something, and to explain these commands when you share or ask about a personal fact that is missing. This is an instruction to the model, not a guarantee.
- Ordinary chat supplies confirmed facts to the model with every message, up to 4000 characters of keys and values. If all your facts fit, all of them are supplied, including facts unrelated to the message. Otherwise facts that share words with the message come first, then the most recent. A fact that no longer fits is skipped, and shorter ones after it can still be included.
- The chat lists the supplied keys under each model reply as “Facts available for this reply”. Echo cannot tell whether the model used them.
- When your facts exceed 4000 characters, the model may say it has no confirmed memory of a fact that is saved but was not supplied. **/recall** and **/memories** read the whole store.
- Exact key lookup reads the entire store and returns the saved value directly.
- Groq can propose candidate memories from recent user messages. The review queue lets you name or edit each candidate and confirm or dismiss it. An explicit confirmation makes it eligible for chat. Dismissing a suggestion suppresses repeats of the same key and value.
- Changing confirmed memory starts a fresh model context for existing chats. This prevents a corrected or forgotten value from returning through earlier turns. The existing browser transcript stays visible, and a notice in the chat says that the context was reset. Replies and background writes that are still running across a memory change are discarded when stale.
- The mood and topic panel is a simple keyword estimate. It does not show the model’s reasoning or affect replies.
- The dream journal remains available to read. Dreams, unreviewed suggestions and old summaries are excluded from factual recall.
- When Groq’s daily token limit is reached, the chat says so and shows when to try again, if Groq gives a time. Memory commands still work.
- General model replies can still make mistakes. **/recall** gives the authoritative result for a named key.

## Notes about unsupported memories

When Echo writes something like “You told me your sister paints”, the app looks for support in all your confirmed facts and in the messages you sent in this chat. If nothing supports the sentence, a small note appears under the reply: “Not found in confirmed memories or recent messages: …”. The reply itself is never blocked or changed. The note means only that no support was found. The sentence may still be true.

The check uses two functions from [Mistikguard](https://github.com/mistik-null/mistikguard). Mnema Light remains the only memory.

- **First step, local.** Phrases such as “you told me” or “I remember your” are compared with your facts and messages by shared words. Replies without an unmatched claim cost nothing extra.
- **Second step, Groq.** Up to 2 unmatched sentences per reply are judged with your key and the chat model. This is up to 2 extra checks, and each may retry once, so up to 4 extra requests. They count toward your Groq limits. The reply appears only after the checks finish. Each request has a 6-second timeout, so a flagged reply usually takes a little longer and can take around 24 seconds longer when Groq is not responding.

Limits

- Only sentences with a memory phrase are checked. “Your sister’s name is Olia” without one is not detected. The phrases are English only.
- The local step can accept a wrong claim that shares two words with a fact or message.
- The judge is a language model and can be wrong in both directions. If it fails, the reply appears normally and nothing in the chat says that the check did not run.
- A third or later unmatched claim in the same reply is not checked.
- Echo’s own replies are not evidence, so a note can appear for something only Echo said earlier. Messages from before a chat reset or a memory change are not evidence either.

## Data and upgrades

Echo is a single-user local app bound to the loopback interface. It answers only requests addressed to **127.0.0.1** or **localhost**, on any port, which stops other websites from reaching it through DNS rebinding. The memory database is **echo_mnema_light.sqlite3**. On a fresh Linux installation the default folder is **~/.local/share/echo-mistik** or **$XDG_DATA_HOME/echo-mistik**. On macOS it is **~/Library/Application Support/echo-mistik**. On Windows it is **%LOCALAPPDATA%\echo-mistik**. An existing portable installation with its database or v0.2 JSON files beside **echo.py** continues to use that folder. Each **ECHO_DATA_DIR** is an independent store.

To try the upgrade on your existing notes, stop old Echo and **copy** its **echo_long_memory.json** and **echo_dreams.json** into a separate data folder. Start the new version against that copy. For example, on Linux Mint, after creating the virtual environment above

    ECHO_DATA_DIR="$HOME/echo-test-data" .venv/bin/python echo.py

Use the same folder for subsequent runs. On the first launch against a folder, the importer brings the old facts and name into the review queue, preserves the session count and imports the dream journal for display. Give an imported fact a stable key before confirming it. The old rolling summary and history snippets stay in the original JSON only. A malformed source file stops migration without a partial import. Fix the file and restart.

Individual edits and forget operations affect the live store. Original JSON files, earlier transcripts, backups and any data already sent to Groq may still contain previous values. The **Clear local memory** button explicitly clears the active store and removes old Echo JSON files in that selected data folder. Use a copy when testing.

SQLite stores this data locally in ordinary files. During model-backed chat, Groq receives the current message, recent conversation and up to 4000 characters of confirmed facts (keys and values). This is more than in 0.4.0, which sent at most 12 facts, and in the original 0.3.0 release, which sent only facts that matched the message. More facts also use more of your Groq token limits. A saved allergy or name, for example, now goes to Groq even when you ask about something else. When a reply contains an unmatched memory claim, Groq also receives up to 2 of its sentences, each with all your messages since the chat’s context last started and at most 12 confirmed facts. Do not confirm facts that you do not want to send. Background suggestion and journal requests also use Groq. The memory page, slash commands and exact recalled answers run locally. Keep separate data folders for different people.

## Code structure

`echo.py` only starts the app. The code is in `echo_app/`, and `mnema_light.py` holds the memory store.

- `config.py`: settings, the data folder and the shared memory store. `BASE_DIR` is the folder of `echo.py`, so portable installs keep their database.
- `prompts.py`: the system prompts and the messages sent with each chat request
- `sessions.py`: chat sessions, context resets and the rate limit
- `commands.py`: slash and natural-language memory commands
- `claims.py`: the Mistikguard check
- `background.py`: memory suggestions and the dream journal
- `estimate.py`: the keyword estimate of mood and topic
- `provider.py`: the Groq client and its daily limit message
- `routes.py`: the Flask app and its routes
- `web/`: the chat page, the memory page and the SVG portrait. `routes.py` inserts `chat.css` and `chat.js` into `chat.html`.

## Verification and source

With the dependencies installed, run the following in the extracted folder

    python -m unittest discover -v

The tests use temporary data and a simulated chat provider. They cover restarts, corrections, forgetting, migration, competing edits, stale background jobs, prompt contents, memory claim notes, the daily limit message, local request checks and release packaging. For a reproducible code-only ZIP, run **python build_source.py** in a clean output folder (the builder writes **dist/** and refuses to overwrite an existing archive).

The builder creates `dist/Echo_Mnema_Light_0.4.0_SL_0.8.1_preview.zip` with the software license and notices. GitHub’s **Code → Download ZIP** also includes the separately licensed media and architecture reports. Contributors can use the [upload checklist](https://github.com/mistik-null/echo-mistik/blob/main/UPLOAD-SAFETY-CHECKLIST.md).

## Live test with the real model

`evals/live_eval.py` checks how Echo behaves with the real Groq model: whether she uses saved facts, invents missing ones, respects corrections, is honest about saving, and whether the notes about unsupported memories are right. It is separate from the unit tests and is in the repository, not in the source ZIP.

    .venv/bin/python evals/live_eval.py

On Windows run

    .venv\Scripts\python evals\live_eval.py

- It needs your Groq key and uses your Groq limits. It reads **GROQ_API_KEY** or asks for the key, and does not save it.
- Each case uses its own temporary memory. Your real Echo memory is not opened.
- If it stops, for example at Groq’s daily limit, run the same command to continue. Add **--fresh** to start again, for example after changing the code or the prompt.
- Answers are written to `evals/results/live.md` and `evals/results/live.json`. Git ignores this folder.
- The checks are simple text rules and model replies vary, so read the failed answers before drawing conclusions.

## Echo and Mistik

Echo is a smaller public implementation of ideas from Mistik. Mnema Light is a small version of my Mnema memory project, made for this app. The private Mistik desktop application has its own memory, profile isolation, avatar and recovery workflows. Echo stores its own history locally.

- [Companion architecture essay](https://github.com/mistik-null/echo-mistik/blob/main/docs/Companion_AI_Architecture_Essay.pdf)
- [Mistik architecture report](https://github.com/mistik-null/echo-mistik/blob/main/docs/Mistik_Architecture_Report_v2.pdf)
- [Earlier design notes and comparison](https://github.com/mistik-null/echo-mistik/blob/5b98505aca505a8684270ea63ce46c0f436c7032/README.md)
- [Mistikguard, a separate project for checking claims against evidence](https://github.com/mistik-null/mistikguard)
