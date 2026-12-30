# SPDX-License-Identifier: Apache-2.0
"""Flask integration tests. All memories are temporary and no remote model is called."""
import concurrent.futures
import http.server
import importlib
import json
import os
import re
import shutil
import site
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from build_source import FILES
from mnema_light import MnemaLight


def setUpModule():
    tmp = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(tmp.cleanup)
    with patch.dict(os.environ, {"ECHO_DATA_DIR":tmp.name}):
        global background, claims, config, echo, keyword_estimate, provider, routes, sessions
        echo = importlib.import_module("echo")
        background = importlib.import_module("echo_app.background")
        claims = importlib.import_module("echo_app.claims")
        config = importlib.import_module("echo_app.config")
        keyword_estimate = importlib.import_module("echo_app.estimate")
        provider = importlib.import_module("echo_app.provider")
        routes = importlib.import_module("echo_app.routes")
        sessions = importlib.import_module("echo_app.sessions")


def answer(text):
    out = Mock()
    msg = Mock()
    msg.message.content = text
    out.choices = [msg]
    return out


class RouteFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = MnemaLight(tmp.name)
        self.enter_patch(patch.object(config, "echo_memory", self.store))
        self.worker = self.enter_patch(patch.object(routes, "schedule_background_cognition"))
        self.provider = self.enter_patch(patch.object(provider, "groq_client"))
        self.create = self.provider.return_value.chat.completions.create
        self.create.return_value = answer("Ordinary model reply.")
        with sessions.sessions_lock:
            sessions.sessions.clear()
        self.enter_patch(patch.object(routes, "check_rate_limit", return_value=True))
        self.client = echo.app.test_client()

    def enter_patch(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def chat(self, text, paid=False, session="test"):
        return self.client.post("/chat",json={"message":text, "session_id":session,
                                              "api_key":"gsk_"+"x"*30 if paid else ""})


class EchoMemoryRoutes(RouteFixture):
    def test_browser_pages_and_local_commands_need_no_key(self):
        self.assertIn(b'Manage memories',self.client.get("/").data)
        self.assertIn(b'Confirmed memories',self.client.get("/memory").data)
        self.assertEqual(self.chat("/remember project.indent = two spaces").status_code, 200)
        self.assertEqual(self.chat("/correct project.indent = four spaces").status_code, 200)
        self.assertEqual(self.chat("/recall project.indent", session="fresh").json["reply"], "project.indent = four spaces")
        self.assertEqual(self.chat("/forget project.indent").status_code,200)
        self.assertIn("No confirmed memory", self.chat("/recall project.indent").json["reply"])
        self.provider.assert_not_called()

    def test_explicit_natural_language_commands_and_tombstone(self):
        for text in ("Remember that my editor is Vim.", "Update my editor to Kate."):
            self.assertEqual(self.chat(text).status_code, 200)
        self.assertEqual(self.chat("What's my editor?").json["reply"], "editor = Kate")
        self.chat("Forget my editor.")
        self.assertIn("No confirmed memory", self.chat("What's my editor?", paid=True).json["reply"])
        self.assertIn("No confirmed memory", self.chat("Do you remember my editor?").json["reply"])
        self.provider.assert_not_called()

    def test_correction_in_active_chat_clears_stale_history_and_prompt(self):
        self.chat("/remember theme = oldSaffron")
        self.create.return_value = answer("oldSaffron in a previous reply")
        self.assertEqual(self.chat("Discuss the theme.", paid=True).status_code, 200)
        self.chat("/correct theme = newCobalt")
        self.create.return_value = answer("Current reply")
        self.assertEqual(self.chat("Discuss the theme again.", paid=True).status_code, 200)
        body = json.dumps(self.create.call_args.kwargs["messages"])
        self.assertIn("newCobalt", body)
        self.assertNotIn("oldSaffron", body)
        self.chat("/forget theme")
        self.chat("Suggest a theme.", paid=True)
        self.assertNotIn("newCobalt", json.dumps(self.create.call_args.kwargs["messages"]))

    def test_unknown_does_not_block_ordinary_chat(self):
        self.assertEqual(self.chat("Explain a queue.", paid=True).json["reply"], "Ordinary model reply.")
        self.create.assert_called_once()

    def test_suggestion_and_journal_are_excluded_from_all_model_messages(self):
        generation = self.store.generation()
        self.store.stage([{"key":"editor","value":"UnconfirmedSample"}],generation)
        self.store.add_dream("UnverifiedSample", "reflection", generation)
        self.chat("Discuss my editor.", paid=True)
        sent = json.dumps(self.create.call_args.kwargs["messages"])
        self.assertNotIn("UnconfirmedSample",sent)
        self.assertNotIn("UnverifiedSample",sent)

    def test_extraction_review_and_optimistic_edit_through_normal_routes(self):
        model = Mock()
        model.chat.completions.create.return_value = answer(json.dumps(
            {"suggestions":[{"key":"editor","value":"Vim"}]}))
        history = [{"role":"user","content":"I like Vim."},{"role":"assistant","content":"I assume blue."}]*3
        background.suggest_memories(model,history,self.store.generation())
        self.assertNotIn("I assume blue.", model.chat.completions.create.call_args.kwargs["messages"][-1]["content"])
        pending, = self.client.get("/api/memory").json["suggestions"]
        accepted = self.client.post("/api/memory", json={"action":"remember","key":"editor","value":"Vim","proposal_id":pending["id"]}).json["fact"]
        self.assertEqual(accepted["source"], "confirmed conversation")
        stale = {"action":"correct","key":"editor","value":"Kate","revision":accepted["revision"]}
        self.assertEqual(self.client.post("/api/memory", json=stale).status_code,200)
        stale["value"] = "stale"
        self.assertEqual(self.client.post("/api/memory", json=stale).status_code,409)
        self.assertEqual(self.client.get("/api/memory").json["facts"][0]["value"],"Kate")

    def test_inflight_reply_cannot_restore_an_edited_fact(self):
        self.chat("/remember editor = OldEditor")
        started, resume = threading.Event(), threading.Event()
        def slow_provider(**kwargs):
            started.set()
            if not resume.wait(6):
                raise RuntimeError("test timed out")
            return answer("Obsolete answer about OldEditor")
        self.create.side_effect = slow_provider
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            def ask():
                return echo.app.test_client().post("/chat",json={"session_id":"same","message":"Discuss my editor.",
                                                                 "api_key":"gsk_"+"x"*30})
            future = pool.submit(ask)
            try:
                self.assertTrue(started.wait(5))
                self.assertEqual(self.chat("/correct editor = NewEditor").status_code, 200)
            finally:
                resume.set()
            self.assertEqual(future.result(timeout=5).status_code,409)
        self.assertEqual(self.chat("/recall editor").json["reply"],"editor = NewEditor")
        self.worker.assert_not_called()

    def test_reset_preserves_durable_facts_and_clear_removes_them(self):
        self.chat("/remember topic = coding")
        self.assertEqual(self.client.post("/reset",json={"session_id":"test"}).status_code,200)
        self.assertEqual(self.client.get("/memory-status").json["memory_status"]["facts_count"],1)
        self.assertEqual(self.client.post("/clear-local-memory",json={}).status_code,200)
        self.assertEqual(self.client.get("/api/memory").json,{"facts":[],"suggestions":[]})
        self.assertIn("No confirmed", self.chat("/recall topic").json["reply"])

    def test_late_clear_fences_existing_chat_and_pending_background_data(self):
        self.chat("/remember location = SampleTown")
        epoch = self.store.generation()
        self.create.return_value = answer("Previous chat mentioned SampleTown")
        self.chat("Discuss my location.", paid=True)
        self.client.post("/clear-local-memory",json={})
        self.store.stage([{"key":"location","value":"SampleTown"}],epoch)
        self.store.add_dream("SampleTown","reflection",epoch)
        self.chat("Suggest a location.",paid=True)
        self.assertNotIn("SampleTown",json.dumps(self.create.call_args.kwargs["messages"]))
        self.assertEqual(self.store.proposals(),[])
        self.assertEqual(self.store.dream_status()["dream_count"],0)

    def test_failed_save_is_not_reported_as_success(self):
        with patch.object(self.store,"change",side_effect=routes.sqlite3.OperationalError("disk unavailable")):
            with self.assertLogs(echo.app.logger, level="ERROR"):
                response = self.chat("/remember editor = Vim")
        self.assertEqual(response.status_code,503)
        self.assertNotIn("reply",response.json)
        self.assertEqual(self.store.entries(),[])

    def test_ordinary_sentences_reach_the_model_and_save_nothing(self):
        for text in ("Change the subject to cooking", "Forget the last question",
                     "Remember that the reason my sister is upset is money",
                     "Remember our meeting is tomorrow", "Update our plan to something simpler",
                     "What do you remember about the war?"):
            with self.subTest(text=text):
                response = self.chat(text, paid=True)
                self.assertEqual((response.status_code, response.json.get("reply")), (200, "Ordinary model reply."))
        self.assertEqual(self.store.entries(), [])
        self.assertEqual(self.store.generation(), 0)

    def test_only_my_questions_are_answered_from_the_store(self):
        self.chat("/remember editor = Vim")
        self.assertEqual(self.chat("What is my editor?", paid=True).json["reply"], "editor = Vim")
        self.provider.assert_not_called()
        for text in ("What is the editor?", "What is our editor?", "What is editor?"):
            with self.subTest(text=text):
                self.assertEqual(self.chat(text, paid=True).json["reply"], "Ordinary model reply.")

    def test_natural_commands_for_a_key_that_never_existed_reach_the_model(self):
        for text in ("Change my mind to yes", "Forget my last message", "Do you remember my birthday?",
                     "What do you remember about my trip?", "Forget my " + "long " * 30 + "story"):
            with self.subTest(text=text):
                response = self.chat(text, paid=True)
                self.assertEqual((response.status_code, response.json.get("reply")), (200, "Ordinary model reply."))
        self.assertEqual(self.store.generation(), 0)

    def test_natural_commands_for_a_forgotten_key_answer_locally(self):
        self.chat("/remember editor = Vim")
        self.chat("/forget editor")
        for text in ("Change my editor to Kate", "Forget my editor", "Do you remember my editor?", "What is my editor?"):
            with self.subTest(text=text):
                response = self.chat(text, paid=True)
                self.assertEqual((response.status_code, response.json.get("reply")),
                                 (200, "No confirmed memory for editor."))
        self.assertEqual(self.store.entries(), [])
        self.provider.assert_not_called()

    def test_slash_commands_for_an_unknown_key_stay_local(self):
        self.assertEqual(self.chat("/recall unknown", paid=True).json["reply"], "No confirmed memory for unknown.")
        for text in ("/correct unknown = x", "/forget unknown"):
            self.assertEqual(self.chat(text, paid=True).status_code, 404)
        self.provider.assert_not_called()

    def test_unmatched_questions_still_receive_saved_facts(self):
        for pair in ("name = Ada", "allergy = peanuts", "job = nurse", "editor = Vim"):
            self.chat("/remember " + pair)
        for text in ("Suggest a snack for me", "Who am I?"):
            with self.subTest(text=text):
                self.assertEqual(self.chat(text, paid=True).status_code, 200)
                sent = json.dumps(self.create.call_args.kwargs["messages"])
                self.assertIn("peanuts", sent)
                self.assertIn("Ada", sent)

    def test_chat_supplies_an_old_unmatched_fact_among_more_than_twelve(self):
        self.chat("/remember allergy = penicillin")
        for i in range(20):
            self.chat(f"/remember convention {i:02} = value {i:02}")
        response = self.chat("Which antibiotics should I avoid?", paid=True).json
        self.assertEqual(len(response["supplied_keys"]), 21)
        self.assertIn("penicillin", json.dumps(self.create.call_args.kwargs["messages"]))

    def test_chat_supplies_at_most_4000_characters_of_facts(self):
        for i in range(21):
            self.chat(f"/remember convention {i:02} = " + "x" * 187)  # 200 characters each
        response = self.chat("Hello", paid=True).json
        self.assertEqual(response["supplied_keys"], [f"convention {i:02}" for i in range(20, 0, -1)])

    def test_chat_reports_the_keys_supplied_to_the_model(self):
        self.assertEqual(self.chat("Hello", paid=True).json["supplied_keys"], [])
        self.chat("/remember name = Ada")
        self.chat("/remember allergy = peanuts")
        response = self.chat("Is my allergy serious?", paid=True).json
        self.assertEqual(response["supplied_keys"], ["allergy", "name"])
        self.assertNotIn("supplied_keys", self.chat("/recall name").json)

    def test_page_calls_supplied_facts_available_and_never_used(self):
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("Facts available for this reply: ", page)
        self.assertIn("data.supplied_keys", page)
        self.assertNotRegex(page, r"(?i)facts used|used facts|memories used")

    def test_system_prompt_covers_supplied_and_missing_facts(self):
        self.chat("Hello", paid=True)
        prompt = self.create.call_args.kwargs["messages"][0]["content"]
        self.assertIn("Use supplied confirmed facts when relevant.", prompt)
        self.assertIn("neither supplied nor in this conversation, say there is no confirmed memory of it", prompt)
        self.assertIn("Do not cite key names in replies.", prompt)

    def test_system_prompt_forbids_promises_to_save_and_says_how(self):
        self.chat("Hello", paid=True)
        prompt = self.create.call_args.kwargs["messages"][0]["content"]
        self.assertIn("You cannot save, correct or delete facts yourself", prompt)
        self.assertIn("Never say or imply that you noted, saved or will remember something", prompt)
        self.assertIn('"Remember that my <topic> is <value>" or /remember <topic> = <value>', prompt)
        self.assertIn("Only when the user shares or asks about a personal fact that is missing", prompt)
        self.assertNotIn("Offer /remember for durable changes", prompt)
        self.assertNotIn("after a local receipt", prompt)
        self.assertNotIn("You now have a small local long-term memory", prompt)

    def test_both_ways_to_save_from_the_system_prompt_work(self):
        for number, text in enumerate(("Remember that my <topic> is <value>", "/remember <topic> = <value>")):
            with self.subTest(text=text):
                self.chat(text.replace("<topic>", f"city {number}").replace("<value>", "Porto"))
                self.assertEqual(self.store.recall(f"city {number}")["value"], "Porto")

    def test_guide_describes_the_fact_budget_and_how_to_save(self):
        page = " ".join(self.client.get("/").get_data(as_text=True).split())
        self.assertIn("up to 4000 characters of confirmed facts", page)
        self.assertIn("Echo cannot save facts from ordinary chat", page)
        self.assertNotIn("up to 12 confirmed local facts", page)

    def test_panel_has_no_invented_progress_or_person_model(self):
        cognition = self.chat("Please fix this code", paid=True).json["cognition"]
        self.assertTrue({"pipeline", "inner_note", "person_model"}.isdisjoint(cognition))
        page = self.client.get("/").get_data(as_text=True)
        for text in ("pipeline", "innerNote", "inner_note", "personModel", "person_model", "person model",
                     "thinkStage", "thinkingTimer", "startThinkingProgress", "LIVE THINKING", "background thinking"):
            with self.subTest(text=text):
                self.assertNotIn(text, page)
        self.assertIn("Simple keyword estimate", page)

    def test_keyword_estimate_matches_whole_words_only(self):
        def estimate(text):
            result = keyword_estimate.build_visible_cognition({"history": []}, text)
            return {k: result[k] for k in ("mode", "emotional_momentum", "narrative_threads")}
        neutral = estimate("")
        self.assertEqual(neutral["narrative_threads"], [])
        for text in ("I know", "Show the address", "My nomad profile", "Prefixes, decoded", "Echoes, invoices"):
            with self.subTest(text=text):
                self.assertEqual(estimate(text), neutral)
        self.assertGreater(estimate("Do it now!")["emotional_momentum"]["concern"],
                           neutral["emotional_momentum"]["concern"])
        self.assertEqual(estimate("Fix it.")["mode"], "practical repair")

    def test_only_loopback_host_names_are_served(self):
        for host in ("127.0.0.1", "127.0.0.1:5000", "localhost", "LOCALHOST:8123"):
            with self.subTest(host=host):
                self.assertEqual(self.client.get("/api/memory", headers={"Host": host}).status_code, 200)
        for host in ("evil.example", "evil.example:5000", "localhost.evil.example", "127.0.0.1.evil.example:5000",
                     "localhost@evil.example", "0.0.0.0:5000", "192.168.1.5:5000", "localhost:x", ""):
            with self.subTest(host=host):
                self.assertEqual(self.client.get("/api/memory", headers={"Host": host}).status_code, 403)
        change = {"action": "remember", "key": "editor", "value": "Vim"}
        self.assertEqual(self.client.post("/api/memory", json=change, headers={"Host": "evil.example"}).status_code, 403)
        self.assertEqual(self.store.entries(), [])

    def test_reset_rejects_json_that_is_not_an_object(self):
        for body in ("[]", '"text"', "1", "null", "true", "{"):
            with self.subTest(body=body):
                response = self.client.post("/reset", data=body, content_type="application/json")
                self.assertEqual(response.status_code, 400)
                self.assertIn("error", response.json)

    def test_cognition_rejects_json_that_is_not_an_object(self):
        for body in ("[]", '"text"', "1", "null", "true", "{"):
            with self.subTest(body=body):
                response = self.client.post("/cognition", data=body, content_type="application/json")
                self.assertEqual(response.status_code, 400)
                self.assertIn("error", response.json)

    def test_chat_command_that_resets_context_says_so_once(self):
        self.assertNotIn("context_notice", self.chat("/remember editor = Vim").json)
        self.assertNotIn("context_notice", self.chat("Hello", paid=True).json)
        response = self.chat("/correct editor = Kate").json
        self.assertEqual(response["reply"], "Saved editor = Kate (revision 2).")
        self.assertIn("fresh context", response["context_notice"])
        # The new context is still empty, so a second change discards nothing.
        self.assertNotIn("context_notice", self.chat("/remember font = mono").json)
        self.assertNotIn("context_notice", self.chat("Hello again", paid=True).json)

    def test_dashboard_change_is_announced_even_after_a_failed_reply(self):
        self.chat("Hello", paid=True)
        self.client.post("/api/memory", json={"action": "remember", "key": "editor", "value": "Vim"})
        self.create.side_effect = RuntimeError("offline")
        with self.assertLogs(echo.app.logger, level="WARNING"):
            self.assertEqual(self.chat("Hello again", paid=True).status_code, 502)
        self.create.side_effect = None
        self.assertIn("context_notice", self.chat("Hello again", paid=True).json)
        self.assertNotIn("context_notice", self.chat("And again", paid=True).json)

    def test_clearing_memory_announces_the_reset_in_open_chats(self):
        self.chat("Hello", paid=True, session="open")
        self.client.post("/clear-local-memory", json={})
        self.assertNotIn("context_notice", self.chat("Hello", paid=True, session="new").json)
        self.assertIn("context_notice", self.chat("Hello", paid=True, session="open").json)
        self.assertEqual(self.client.get("/memory-status").json["memory_status"]["sessions"], 2)

    def test_page_shows_the_context_notice(self):
        self.assertIn("appendMsg('system', data.context_notice)", self.client.get("/").get_data(as_text=True))


class MemoryRequestsInWords(RouteFixture):
    """More ways to ask for a memory change. The app does the work and writes the reply, not the model."""

    def sent(self):
        return json.dumps(self.create.call_args.kwargs["messages"])

    def assert_ordinary(self, text):
        self.create.reset_mock()
        response = self.chat(text, paid=True)
        self.assertEqual((response.status_code, response.json.get("reply")), (200, "Ordinary model reply."))
        self.create.assert_called_once()

    def test_please_forget_my_street_removes_an_unsaved_value_from_the_chat(self):
        self.create.return_value = answer("Elm Street 5 sounds lovely.")
        self.chat("My street is Elm Street 5.", paid=True)
        self.create.reset_mock()
        self.create.return_value = answer("I will forget it.")
        response = self.chat("Please forget my street.", paid=True)
        self.create.assert_not_called()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json["local"])
        self.assertIn("Nothing was saved about your street", response.json["reply"])
        self.assertIn("no longer sent to the model", response.json["reply"])
        self.assertNotIn("Elm", response.json["reply"])
        self.create.return_value = answer("Ordinary model reply.")
        self.assert_ordinary("What is my street?")
        self.assertNotIn("Elm", self.sent())
        self.assertEqual(self.store.entries(), [])

    def test_ways_to_forget_a_saved_fact(self):
        for text in ("Forget my street", "forget my street!", "Please forget my street.", "Can you forget my street?",
                     "Could you please forget my street?", "Please, can you forget my street?",
                     "Forget my street, please.", "Forget my street please", "Forget my street. Forget it.",
                     "I don't want you to remember my street any more.", "I don’t want you to remember my street anymore",
                     "I do not want you to remember my street!",
                     "I don't want you to remember my street any more. Forget it.",
                     "I don't want you to remember my street. Please forget it!"):
            with self.subTest(text=text):
                self.chat("/remember street = Elm")
                self.assertEqual(self.chat(text, paid=True).json.get("reply"), "Forgot street.")
                self.assertIsNone(self.store.recall("street"))
        self.provider.assert_not_called()

    def test_ways_to_correct_a_saved_fact(self):
        for text in ("Correction: my street is Oak now", "Correction, my street is Oak.",
                     "Correction: my street is now Oak!", "I was wrong, my street is Oak",
                     "I was wrong. My street is Oak.", "Change my street to Oak", "Please change my street to Oak.",
                     "Can you change my street to Oak?", "Could you please update my street to Oak!",
                     "Change my street to Oak, please."):
            with self.subTest(text=text):
                self.chat("/remember street = Elm")
                self.assertRegex(self.chat(text, paid=True).json.get("reply", ""), r"^Saved street = Oak \(revision \d+\)\.$")
                self.chat("/forget street")
        self.provider.assert_not_called()

    def test_ways_to_remember_including_past_events(self):
        for number, (text, value) in enumerate((
                ("Remember that my {} was in May", "in May"), ("Please remember that my {} was in May.", "in May"),
                ("Can you remember that my {} is long?", "long"), ("Could you remember my {} were fun!", "fun"),
                ("Remember that my {} is please", "please"))):
            with self.subTest(text=text):
                key = f"trip {number}"
                self.assertEqual(self.chat(text.format(key), paid=True).status_code, 200)
                self.assertEqual((self.store.recall(key) or {}).get("value"), value)
        self.provider.assert_not_called()

    def test_a_saved_key_that_contains_the_separator_can_be_corrected(self):
        self.chat("Remember that my trip to Rome was in May")
        self.chat("Change my trip to Rome to in June", paid=True)
        self.assertEqual(self.store.recall("trip to Rome")["value"], "in June")
        self.chat("Correction: my trip to Rome was in July", paid=True)
        self.assertEqual(self.store.recall("trip to Rome")["value"], "in July")
        self.provider.assert_not_called()

    def test_correcting_something_unsaved_is_ordinary_chat_and_keeps_the_context(self):
        for statement, text in (
                ("My essay is too long.", "Can you change my essay to a shorter version?"),
                ("My code is broken.", "Update my code to use a loop."),
                ("My train is delayed.", "I was wrong, my train is on time."),
                ("My favourite band is Velmora.", "Correction: my favourite band is Oskavinter now.")):
            with self.subTest(text=text):
                self.chat(statement, paid=True, session=text)
                self.create.reset_mock()
                response = self.chat(text, paid=True, session=text)
                self.assertEqual((response.status_code, response.json.get("reply")), (200, "Ordinary model reply."))
                self.create.assert_called_once()
                sent = self.create.call_args.kwargs["messages"]
                self.assertIn({"role": "user", "content": statement}, sent)
                self.assertEqual(sent[-1], {"role": "user", "content": text})
        self.assertEqual((self.store.entries(), self.store.generation()), ([], 0))

    def test_a_forgotten_key_mentioned_again_in_the_chat_is_cleared_from_it(self):
        self.chat("/remember street = Elm")
        self.chat("/forget street")
        self.chat("My street was Elm.", paid=True)
        self.assertIn("Nothing was saved about your street", self.chat("Forget my street", paid=True).json["reply"])
        self.assert_ordinary("Hello")
        self.assertNotIn("Elm", self.sent())

    def test_forgetting_an_unsaved_value_affects_only_this_chat(self):
        self.chat("My street is Elm.", paid=True, session="other")
        self.assert_ordinary("Forget my street")
        self.chat("Hello", paid=True, session="other")
        self.assertIn("Elm", self.sent())

    def test_forgetting_an_unsaved_value_removes_its_suggestion(self):
        self.chat("My street is Elm.", paid=True)
        self.store.stage([{"key": "Street", "value": "Elm"}, {"key": "editor", "value": "Vim"}], self.store.generation())
        self.chat("Forget my street", paid=True)
        self.assertEqual([item["label"] for item in self.store.proposals()], ["editor"])

    def test_a_running_reply_cannot_restore_the_cleared_chat(self):
        self.chat("My street is Elm.", paid=True)
        def forget_meanwhile(**kwargs):
            self.chat("Forget my street")
            return answer("You live on Elm.")
        self.create.side_effect = forget_meanwhile
        self.assertEqual(self.chat("Where do I live?", paid=True).status_code, 409)
        self.create.side_effect = None
        self.assert_ordinary("Hello")
        self.assertNotIn("Elm", self.sent())

    def test_ordinary_sentences_are_not_memory_requests(self):
        for text in ("Forget my last question", "Please forget my last question.", "Forget it, let's talk about music",
                     "Forget it.", "Change my mind", "Change my mind to yes", "Can you change my mind?",
                     "I was wrong", "I was wrong, my apologies", "Correction: the street is Oak",
                     "I don't want you to remember the war", "Please forget my birthday.",
                     "I was wrong, my birthday is in June"):
            with self.subTest(text=text):
                self.chat("My last question was about Elm and my mind is made up.", paid=True, session=text)
                self.create.reset_mock()
                response = self.chat(text, paid=True, session=text)
                self.assertEqual((response.status_code, response.json.get("reply")), (200, "Ordinary model reply."))
                self.create.assert_called_once()
                self.assertIn("Elm", self.sent())
        self.assertEqual((self.store.entries(), self.store.generation()), ([], 0))

    def test_a_plain_statement_saves_nothing(self):
        self.assert_ordinary("My street is Elm")
        self.assertEqual(self.store.entries(), [])
        self.chat("/remember street = Oak")
        self.assert_ordinary("My street is Elm")
        self.assertEqual(self.store.recall("street")["value"], "Oak")


class GroqDailyLimit(RouteFixture):
    """The real SDK client receives a 429 from a local server that stands in for Groq."""

    def setUp(self):
        real_client = provider.groq_client  # Before the fixture replaces it.
        super().setUp()
        test = self

        class Groq(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                body = json.dumps({"error": {"message": test.detail, "type": "tokens", "code": "rate_limit_exceeded"}}).encode()
                self.send_response(429)
                for name, value in {**test.headers, "Content-Type": "application/json", "Content-Length": len(body)}.items():
                    self.send_header(name, str(value))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Groq)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.enter_patch(patch.object(provider, "GROQ_BASE_URL", f"http://127.0.0.1:{server.server_port}"))
        client = real_client("gsk_" + "x"*30, max_retries=0)
        self.addCleanup(client.close)
        self.provider.return_value = client

    def limited(self, detail, headers=None):
        self.detail = "Rate limit reached for model `m` in organization `org_private` on " + detail
        self.headers = headers or {}
        with self.assertLogs(echo.app.logger, level="WARNING") as logs:
            result = self.chat("Hello", paid=True)
        self.assertNotIn("org_private", result.get_data(as_text=True) + "\n".join(logs.output))
        return result.status_code, result.json["error"]

    TPD = "tokens per day (TPD): Limit 200000, Used 199000, Requested 5000."

    def test_message_names_the_limit_and_groqs_time(self):
        for detail, headers, wait in (
                (self.TPD, {"retry-after": "411"}, "7 minutes"),
                (self.TPD + " Please try again in 6m50.832s.", {}, "7 minutes"),
                (self.TPD + " Please try again in 1h12m3.5s.", {}, "1 hour 13 minutes"),
                (self.TPD + " Please try again in 2h0m0s.", {}, "2 hours"),
                (self.TPD + " Please try again in 850ms.", {}, "1 minute"),
                (self.TPD + " Please try again in 6m50s.", {"retry-after": "soon"}, "7 minutes")):
            with self.subTest(detail=detail, headers=headers):
                status, error = self.limited(detail, headers)
                self.assertEqual(status, 429)
                self.assertIn("daily token limit", error)
                self.assertIn(f"Try again in about {wait}.", error)

    def test_without_a_time_no_time_is_invented(self):
        status, error = self.limited(self.TPD)
        self.assertEqual(status, 429)
        self.assertIn("daily token limit", error)
        self.assertIn("Groq did not say when", error)
        self.assertNotIn("Try again in about", error)

    def test_other_limits_keep_the_general_message(self):
        status, error = self.limited("tokens per minute (TPM): Limit 8000. Please try again in 5s.", {"retry-after": "5"})
        self.assertEqual(status, 502)
        self.assertNotIn("daily", error)


CLAIM = "You told me your sister Olia paints."
NOTE = "Not found in confirmed memories or recent messages: "


class MemoryClaimNotes(RouteFixture):
    """Replies that claim a memory are checked. The chat model and the judge are both simulated."""

    def setUp(self):
        super().setUp()
        self.reply = "Ordinary model reply."
        self.verdict = '{"supported": false, "reason": "no basis"}'
        self.judged = []
        self.create.side_effect = self.respond
        # Without its own handler the app logger only propagates, so assertLogs() on the root sees every record.
        self.enter_patch(patch.object(echo.app.logger, "handlers", []))

    def respond(self, **kwargs):
        prompt = kwargs["messages"][0]["content"]
        if not prompt.startswith("You are a fact-checker"):
            return answer(self.reply)
        self.judged.append(kwargs)
        if isinstance(self.verdict, Exception):
            raise self.verdict
        return answer(self.verdict)

    def ask(self, text="Hello", reply=CLAIM):
        self.reply = reply
        response = self.chat(text, paid=True)
        self.assertEqual((response.status_code, response.json.get("reply")), (200, reply))
        return response.json["unsupported_claims"]

    def prompt(self, index=-1):
        return self.judged[index]["messages"][0]["content"]

    def test_unsupported_claim_is_returned_beside_the_unchanged_reply(self):
        reply = "Good morning. " + CLAIM + " Shall we begin?"
        self.assertEqual(self.ask(reply=reply), [CLAIM])
        self.assertEqual(len(self.judged), 1)
        self.assertEqual(self.judged[0]["model"], config.GROQ_MODEL)

    def test_ordinary_reply_makes_no_extra_call(self):
        self.assertEqual(self.ask(reply="A queue is first in, first out."), [])
        self.provider.assert_called_once()
        self.create.assert_called_once()

    def test_local_reply_has_no_claim_field(self):
        self.assertNotIn("unsupported_claims", self.chat("/remember editor = Vim").json)

    def test_claim_matching_a_confirmed_fact_makes_no_extra_call(self):
        self.chat("/remember sister = Olia")
        self.assertEqual(self.ask(), [])
        self.assertEqual(self.judged, [])

    def test_local_check_reads_every_fact_beyond_those_supplied(self):
        self.chat("/remember sister = Olia")
        for i in range(20):
            self.chat(f"/remember convention {i:02} = " + "x" * 187)  # 200 characters each
        self.assertEqual(self.ask("Good morning"), [])
        supplied = json.dumps(self.create.call_args.kwargs["messages"])
        self.assertNotIn("sister", supplied)
        self.assertEqual(self.judged, [])

    def test_claim_matching_the_current_message_makes_no_extra_call(self):
        self.assertEqual(self.ask("My sister Olia sings."), [])
        self.assertEqual(self.judged, [])

    def test_claim_the_judge_supports_creates_no_note(self):
        self.verdict = '{"supported": true, "reason": "same meaning"}'
        self.assertEqual(self.ask("My sibling makes art."), [])
        self.assertEqual(len(self.judged), 1)

    def test_echo_replies_are_never_evidence(self):
        self.ask(reply="Your sister Olia paints.")
        self.assertEqual(self.ask("Go on"), [CLAIM])
        evidence = self.prompt().split("THE CLAIM TO CHECK:")[0]
        self.assertIn("- Go on", evidence)
        self.assertNotIn("Olia", evidence)

    def test_judge_failure_returns_the_reply_without_a_note(self):
        for verdict in (RuntimeError("offline"), "not json", "", '{"supported": "no"}'):
            with self.subTest(verdict=verdict):
                self.judged.clear()
                self.verdict = verdict
                with self.assertLogs(echo.app.logger, level="WARNING"):
                    self.assertEqual(self.ask(), [])
                self.assertEqual(len(self.judged), 2)

    def test_any_exception_in_the_check_returns_the_reply(self):
        for name in ("audit_reply", "judge_claim_detailed"):
            with self.subTest(name=name), patch.object(claims, name, side_effect=ValueError("PrivateText")):
                with self.assertLogs(level="DEBUG") as logs:
                    self.assertEqual(self.ask(), [])
                self.assertNotIn("PrivateText", "\n".join(logs.output))

    def test_message_text_and_facts_are_never_logged(self):
        self.chat("/remember hobby = PrivateFact")
        self.verdict = RuntimeError("provider echoed PrivateError")
        with self.assertLogs(level="DEBUG") as logs:
            self.assertEqual(self.ask("PrivateMessage", "You told me about PrivateClaim."), [])
        self.assertNotIn("Private", "\n".join(logs.output))

    def test_at_most_two_claims_are_judged(self):
        claims = ["You told me your sister Olia paints.", "You mentioned a holiday in Norway.",
                  "You said your brother repairs clocks."]
        self.assertEqual(self.ask(reply=" ".join(claims)), claims[:2])
        self.assertEqual(len(self.judged), 2)

    def test_judge_receives_only_facts_ranked_for_the_claim(self):
        self.chat("/remember relative = Olia")
        for i in range(20):
            self.chat(f"/remember convention {i:02} = value {i:02}")
        self.ask("Good morning")
        facts = self.prompt().split("STORED MEMORY:\n")[1].split("\n\n")[0].splitlines()
        self.assertEqual(len(facts), 12)
        self.assertEqual(facts[0], "- relative = Olia")

    def test_local_check_reads_messages_dropped_from_the_model_history(self):
        self.ask("My sister Olia sings.", reply="Lovely.")
        for i in range(14):
            self.ask(f"Filler {i}", reply="Noted.")
        self.assertEqual(self.ask(), [])
        self.assertNotIn("Olia", json.dumps(self.create.call_args.kwargs["messages"]))
        self.assertEqual(self.judged, [])

    def test_judge_receives_every_message_when_there_are_more_than_six(self):
        sent = ["My sibling makes art."] + [f"Filler {i}" for i in range(14)]
        for text in sent:
            self.ask(text, reply="Noted.")
        self.ask("Current question")
        messages = self.prompt().split("RECENT USER MESSAGES:\n")[1].split("\n\nTHE CLAIM")[0]
        self.assertEqual(messages.splitlines(), ["- " + text for text in sent + ["Current question"]])

    def test_earlier_messages_stop_being_evidence_after_a_reset(self):
        def reset():
            self.client.post("/reset", json={"session_id": "test"})
        def clear():
            self.client.post("/clear-local-memory", json={})
        def change():
            self.chat("/remember editor = Vim")
        for discard in (reset, clear, change):
            with self.subTest(discard=discard.__name__):
                self.ask("My sister Olia sings.", reply="Lovely.")
                discard()
                self.assertEqual(self.ask(), [CLAIM])
                self.assertNotIn("sings", self.prompt())

    def test_judge_uses_the_users_key_a_short_timeout_and_no_client_retries(self):
        self.ask()
        self.provider.assert_called_with("gsk_" + "x"*30, timeout=config.CLAIM_CHECK_TIMEOUT_SECONDS, max_retries=0)
        self.assertLessEqual(config.CLAIM_CHECK_TIMEOUT_SECONDS, 10)

    def test_html_in_a_claim_is_returned_verbatim(self):
        claim = "You told me <img src=x onerror=alert(1)> is your sister."
        self.assertEqual(self.ask(reply=claim), [claim])

    def test_memory_changed_while_the_judge_runs_discards_the_reply(self):
        self.chat("/remember hobby = OldHobby")
        self.reply = CLAIM + " You mentioned a holiday in Norway."
        started, resume = threading.Event(), threading.Event()
        def slow_judge(**kwargs):
            result = self.respond(**kwargs)
            if self.judged:
                started.set()
                if not resume.wait(6):
                    raise RuntimeError("test timed out")
            return result
        self.create.side_effect = slow_judge
        def ask():
            return echo.app.test_client().post("/chat", json={"session_id": "same", "message": "Hello",
                                                              "api_key": "gsk_" + "x"*30})
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            future = pool.submit(ask)
            try:
                self.assertTrue(started.wait(5))
                self.assertEqual(self.chat("/correct hobby = NewHobby").status_code, 200)
            finally:
                resume.set()
            response = future.result(timeout=5)
        self.assertEqual(response.status_code, 409)
        self.assertNotIn("reply", response.json)
        # The reply is already stale, so the second claim is not sent.
        self.assertEqual(len(self.judged), 1)
        self.worker.assert_not_called()

    @unittest.skipUnless(shutil.which("node"), "Node.js is not installed")
    def test_page_shows_the_note_as_plain_text(self):
        page = self.client.get("/").get_data(as_text=True)
        functions = "".join(re.search(rf"  function {name}\(.*?\n  }}\n", page, re.S).group(0)
                            for name in ("escapeHtml", "appendMsg"))
        claim = "You told me <img src=x onerror=alert(1)> is your sister."
        script = """
            const element = () => ({children: [], appendChild(c) { this.children.push(c); }});
            const chat = element();
            const document = {getElementById: () => chat, createElement: element};
            %s
            appendMsg('echo', 'Hi', [], [%s]);
            appendMsg('echo', 'Hi', [], []);
            console.log(JSON.stringify(chat.children.map(m => m.children)));
        """ % (functions, json.dumps(claim))
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
        flagged, plain = json.loads(result.stdout)
        self.assertEqual([n["textContent"] for n in flagged], [NOTE + claim])
        self.assertNotIn("innerHTML", flagged[0])
        self.assertEqual(plain, [])

    def test_page_passes_claims_to_the_note_and_does_not_accuse(self):
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("appendMsg('echo', data.reply, data.supplied_keys, data.unsupported_claims)", page)
        self.assertIn("note.textContent = '" + NOTE + "'", page)
        self.assertNotRegex(page, r"(?i)\b(lie|lied|lying|fabricat\w*|hallucinat\w*)\b")


class GroqClientOptions(unittest.TestCase):
    def test_options_reach_the_client(self):
        client = provider.groq_client("gsk_" + "x"*30, timeout=5, max_retries=0)
        self.addCleanup(client.close)
        self.assertEqual((client.timeout, client.max_retries), (5, 0))


class InstalledFolder(unittest.TestCase):
    """Runs a copy of the packaged files in a fresh process, without ECHO_DATA_DIR."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.user = Path(tmp.name).resolve() / "user"
        self.folder = self.user.parent / "echo"
        for name in FILES:
            target = self.folder / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(Path(__file__).parent / name, target)

    def run_echo(self, expression, **extra):
        # The home folder is temporary, so a failed lookup cannot open the real memory of whoever runs the tests.
        env = dict(os.environ, HOME=str(self.user), XDG_DATA_HOME=str(self.user), LOCALAPPDATA=str(self.user),
                   PYTHONUSERBASE=site.getuserbase(), **extra)
        env.pop("ECHO_DATA_DIR", None)
        code = "import json, echo; client = echo.app.test_client(); print(json.dumps(" + expression + "))"
        result = subprocess.run([sys.executable, "-c", code], cwd=self.folder, env=env,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_database_beside_echo_py_is_still_used(self):
        MnemaLight(self.folder).change("remember", "editor", "Vim")
        facts = self.run_echo("client.get('/api/memory').json['facts']")
        self.assertEqual([(f["key"], f["value"]) for f in facts], [("editor", "Vim")])
        self.assertFalse(self.user.exists())

    def test_old_json_files_beside_echo_py_are_still_used(self):
        for name, content, expected in (("echo_long_memory.json", {"facts": ["Likes Vim"]}, [1, 0]),
                                        ("echo_dreams.json", {"thoughts": [{"text": "A quiet note"}]}, [0, 1])):
            with self.subTest(name=name):
                (self.folder / name).write_text(json.dumps(content), encoding="utf-8")
                status = self.run_echo("client.get('/memory-status').json")
                self.assertEqual([status["memory_status"]["pending_count"], status["dream_status"]["dream_count"]],
                                 expected)
                self.assertTrue((self.folder / "echo_mnema_light.sqlite3").is_file())
                self.assertFalse(self.user.exists())
                (self.folder / name).unlink()
                (self.folder / "echo_mnema_light.sqlite3").unlink()

    def test_database_inside_echo_app_is_ignored(self):
        MnemaLight(self.folder / "echo_app").change("remember", "editor", "Vim")
        self.assertEqual(self.run_echo("client.get('/api/memory').json['facts']"), [])
        self.assertFalse((self.folder / "echo_mnema_light.sqlite3").exists())
        self.assertTrue(self.user.exists())

    def test_images_beside_echo_py_are_served_with_svg_fallback(self):
        types = "[client.get(p).mimetype for p in ('/echo-image', '/echo-gif', '/face')]"
        self.assertEqual(self.run_echo(types), ["image/svg+xml"] * 3)
        (self.folder / "echo.jpg").write_bytes(b"jpg")
        self.assertEqual(self.run_echo(types), ["image/jpeg", "image/jpeg", "image/svg+xml"])
        (self.folder / "echo.gif").write_bytes(b"gif")
        self.assertEqual(self.run_echo("[client.get(p).get_data(as_text=True) for p in ('/echo-image', '/echo-gif')]"),
                         ["jpg", "gif"])

    def test_model_name_is_filled_in_and_escaped(self):
        page = self.run_echo("client.get('/').get_data(as_text=True)", ECHO_GROQ_MODEL="""a<b>&"c'""")
        self.assertEqual(page.count("a&lt;b&gt;&amp;&quot;c&#x27;"), 2)
        self.assertNotIn("a<b>", page)
        self.assertNotIn("__ECHO_", page)

    def test_page_script_turns_newlines_into_breaks(self):
        self.assertIn(r"replace(/\n/g, '<br>')", self.run_echo("client.get('/').get_data(as_text=True)"))


if __name__ == "__main__":
    unittest.main()
