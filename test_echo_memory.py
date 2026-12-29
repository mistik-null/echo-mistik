# SPDX-License-Identifier: Apache-2.0
"""Flask integration tests. All memories are temporary and no remote model is called."""
import concurrent.futures
import importlib
import json
import os
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from mnema_light import MnemaLight


def setUpModule():
    tmp = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(tmp.cleanup)
    with patch.dict(os.environ, {"ECHO_DATA_DIR":tmp.name}):
        global echo
        echo = importlib.import_module("echo")


def answer(text):
    out = Mock()
    msg = Mock()
    msg.message.content = text
    out.choices = [msg]
    return out


class EchoMemoryRoutes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = MnemaLight(tmp.name)
        self.enter_patch(patch.object(echo, "echo_memory", self.store))
        self.worker = self.enter_patch(patch.object(echo, "schedule_background_cognition"))
        self.provider = self.enter_patch(patch.object(echo, "groq_client"))
        self.create = self.provider.return_value.chat.completions.create
        self.create.return_value = answer("Ordinary model reply.")
        with echo.sessions_lock:
            echo.sessions.clear()
        self.enter_patch(patch.object(echo, "check_rate_limit", return_value=True))
        self.client = echo.app.test_client()

    def enter_patch(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def chat(self, text, paid=False, session="test"):
        return self.client.post("/chat",json={"message":text, "session_id":session,
                                              "api_key":"gsk_"+"x"*30 if paid else ""})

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
        echo.suggest_memories(model,history,self.store.generation())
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
        with patch.object(self.store,"change",side_effect=echo.sqlite3.OperationalError("disk unavailable")):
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
            result = echo.build_visible_cognition({"history": []}, text)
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


if __name__ == "__main__":
    unittest.main()
