# Echo release notes

## [Unreleased]

- Add an optional Sophrometis Light chat path with selective retrieval, bounded review, context invalidation and loopback tests. See [the preview guide](SOPHROMETIS.md).

- Echo recognises more ways to ask for a memory change, with or without “please”, “can you” or “could you” and a final “.”, “!” or “?”. Examples: “Please forget my street.”, “I don’t want you to remember my street any more. Forget it.”, “Correction: my street is Oak now”, “I was wrong, my street is Oak” and “Remember that my trip was in May”. Previously some of these reached the model, which could promise to forget and then repeat the value.
- If you ask to forget something that was never saved but that you mentioned as “my … is …” in this chat, the chat context is cleared, so the value is not sent to the model again. The reply says that nothing was saved. A correction of something that was never saved is ordinary chat and clears nothing. Ordinary chat still saves nothing.
- A final “!” or “?” and a final “, please” are no longer saved as part of a value given in words. Slash commands keep the exact text.
- When Groq’s daily token limit is reached, the chat says so and shows when to try again, if Groq gives a time.
- **Privacy change:** more confirmed facts are now sent to Groq. Every ordinary chat message carries up to 4000 characters of keys and values instead of at most 12 facts, so an older fact such as an allergy is no longer left out just because you saved 12 newer ones. Facts that match the message come first, then the most recent. This also uses more of your Groq token limits. The check for unsupported memories still sends at most 12 facts.
- Echo is told that she cannot save anything herself and must never say that she noted, saved or will remember something. When you share or ask about a personal fact that is missing, she should explain “Remember that my \<topic\> is \<value\>” and `/remember <topic> = <value>`. This is an instruction, not a guarantee.
- `evals/live_eval.py` tests Echo with the real model and your own Groq key. See the README.
- The code is split into modules in `echo_app/`, and `echo.py` is now a small starter. Start Echo with `python echo.py` as before. This split changes no behaviour, dependencies or database.
- Settings such as `PORT` moved from `echo.py` to `echo_app/config.py`.
- The source ZIP includes `echo_app/` with its subfolders.

## v0.4.0 · Notes about unsupported memories

- When a reply claims a memory that neither your confirmed facts nor your messages in this chat support, a note under it says “Not found in confirmed memories or recent messages”. The reply is never blocked or changed.
- **Cost and privacy:** a flagged reply uses up to 2 extra Groq checks with your key. Each may retry once, and the reply takes longer. Each check sends the sentence, your messages in this chat and at most 12 confirmed facts. Other replies make no extra request.
- Known limits: “Your sister’s name is Olia” without a memory phrase is not detected. The judge can be wrong, and if it fails the reply appears without any sign that the check did not run.
- New dependency: [mistikguard](https://github.com/mistik-null/mistikguard) 0.1.2 or later, below 0.2. Run `pip install -r requirements.txt` again when upgrading. Only its claim check is used. Mnema Light remains the only memory.
- `/cognition` returns 400 for JSON that is not an object.
- **Privacy change:** more confirmed facts are now sent to Groq. In this version every ordinary chat message carries at most 12 confirmed facts, including facts unrelated to the message. Previously only matching facts were sent.
- Natural-language memory phrases now require “my”. Sentences such as “Change the subject to cooking” go to the model, as do requests about a key that was never saved. “What is the editor?” and “What is editor?” are no longer answered from the store. Slash commands are unchanged.
- A natural request to correct or forget an already forgotten key now answers “No confirmed memory”.
- Each model reply lists the facts that were available to it. Echo does not know which of them the model used.
- The system prompt asks the model to say when it has no confirmed memory of a personal fact. This is an instruction, not a guarantee.
- The side panel no longer shows invented thinking steps, an inner note or a person model. The mood and topic display remains, labelled as a simple keyword estimate, and matches whole words.
- Requests with a Host other than 127.0.0.1 or localhost are refused. `/reset` returns 400 for JSON that is not an object.
- The chat shows a notice when a memory change resets its context.
- No database schema changes.

## v0.3.0 · Mnema Light

- Confirm, recall, correct and forget named facts in chat or the memory dashboard. These operations work offline.
- SQLite transactions persist one current value per key, with revision checks, change history and revocation.
- Old JSON facts become suggestions for review. The old summary and the dream journal stay outside factual recall.
- The model receives relevant current facts. A memory change invalidates earlier conversation context and outstanding results.
- Groq chat defaults to openai/gpt-oss-120b. Set ECHO_GROQ_MODEL to use a different compatible model.
- The source ZIP includes the application, memory dashboard, README, change log, tests and builder. Local notes, keys, images and reports are excluded.

## v0.2.0 · Code licensing and source distribution

- Echo software is now available under Apache 2.0, including commercial use under its terms.
- Separate artwork, animation and PDF documents keep their existing noncommercial license.
- The new offline source builder packages the application without those assets. The existing embedded SVG face remains available.
- The revised guide explains local storage, remote inference, shared-file limitations and the relationship to private Mistik.
- No chat logic, memory format or data migration changes. Existing users should keep their personal JSON files private and outside any archive they distribute.

## v0.1.0

[First public Linux release](https://github.com/obscuraknight/echo-mistik/releases/tag/v0.1.0). Its original files and licensing remain unchanged.
