# Echo release notes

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
