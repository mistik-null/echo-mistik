"""Offline Flask tests. Run in a fresh Python process."""
import json
import os
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

root = tempfile.TemporaryDirectory()
os.environ.update(ECHO_SOPHROMETIS_LIGHT="1", ECHO_DATA_DIR=root.name)
from echo_app import config, provider
from echo_app.routes import app

config.RATE_LIMIT_SECONDS = 0
app.testing = True


class Integration(unittest.TestCase):
    def setUp(self):
        self.http = app.test_client()
        self.http.post("/clear-local-memory", json={})
        self.calls = []
        self.answers = []
        self.hook = None
        self.closed = 0
        self.chat = NS(completions=NS(create=self.create))
        self.factory = self.enterContext(patch.object(provider, "groq_client", return_value=self))

    def close(self):
        self.closed += 1

    def with_options(self, **kw):
        self.assertEqual(kw["max_retries"], 0)
        return self

    def create(self, **kw):
        self.calls.append(kw)
        if self.hook:
            self.hook()
        answer = self.answers.pop(0) if self.answers else "Hello."
        if isinstance(answer, Exception):
            raise answer
        return NS(choices=[NS(message=NS(content=answer))])

    def send(self, message, sid="a", code=200, key="gsk_"+"x"*30):
        r = self.http.post("/chat", json=dict(session_id=sid, message=message, api_key=key))
        self.assertEqual(r.status_code, code, r.json)
        return r.json

    def payload(self):
        return json.loads(self.calls[-1]["messages"][-1]["content"])

    def test_commands(self):
        for cmd in ("/remember city = Berlin", "/recall city", "/correct city = Athens", "/forget city"):
            self.assertTrue(self.send(cmd, key=None)["local"])
        self.factory.assert_not_called()

    def test_correction_forget(self):
        self.send("/remember city = Berlin")
        self.send("/remember editor = Vim")
        self.assertEqual(self.send("Plan a city walk")["supplied_keys"], ["city"])
        self.assertNotIn("Vim", str(self.payload()))
        self.send("/correct city = Athens")
        self.assertIn("reset", self.send("Plan a city walk")["context_notice"])
        self.assertEqual(self.payload()["prior_turns"], [])
        self.assertIn("Athens", str(self.payload()))
        self.send("/forget city")
        self.send("Plan a city walk")
        self.assertEqual(self.payload()["confirmed_facts"], [])
        self.assertEqual(self.payload()["prior_turns"], [])

    def test_sessions(self):
        sid = "π"*200
        self.send("First", sid)
        self.send("Second", sid)
        self.assertEqual(self.payload()["prior_turns"][0]["user"], "First")
        self.send("Third")
        self.assertFalse(self.payload()["prior_turns"])
        self.assertEqual(self.closed, 3)

    def test_unsaved(self):
        self.send("My street is Lavender")
        self.assertTrue(self.send("Forget my street", key=None)["local"])
        self.send("Next")
        self.assertFalse(self.payload()["prior_turns"])

    def test_reset(self):
        self.send("First")
        self.http.post("/reset", json={"session_id":"a"})
        self.send("Second")
        self.assertFalse(self.payload()["prior_turns"])

    def test_clear(self):
        self.send("First")
        self.http.post("/clear-local-memory", json={})
        self.send("Second")
        self.assertFalse(self.payload()["prior_turns"])

    def test_midflight_reset(self):
        self.hook = lambda: self.http.post("/reset", json={"session_id":"a"})
        self.assertNotIn("reply", self.send("Hello", code=409))

    def test_midflight_forget(self):
        seen = []
        self.hook = lambda: seen.append(self.send("Forget my street", key=None))
        self.send("My street is Lavender", code=409)
        self.assertTrue(seen[0]["local"])
        self.hook = None
        self.send("Next")
        self.assertFalse(self.payload()["prior_turns"])

    def test_midflight_busy(self):
        seen = []
        self.hook = lambda: seen.append(self.send("Concurrent", code=409))
        self.send("Hello")
        self.assertEqual(len(seen), 1)
        self.assertEqual(len(self.calls), 1)

    def test_midflight_write(self):
        self.hook = lambda: config.echo_memory.change("remember", "city", "Athens")
        self.assertNotIn("reply", self.send("Hello", code=409))

    def test_unsupported(self):
        self.answers = ["I remember your editor is Vim.", '{"supported":false,"reason":"missing"}']
        result = self.send("Which editor?")
        self.assertEqual(result["sophrometis"]["unsupported_count"], 1)
        self.assertIn("lacked support", result["context_notice"])
        self.send("Next")
        self.assertNotIn("Vim", str(self.payload()))

    def test_unknown(self):
        self.answers = ["I remember your editor is Vim.", "invalid", "invalid"]
        result = self.send("Which editor?")
        self.assertIn("incomplete", result["context_notice"])
        self.assertIn("Vim", result["reply"])

    def test_error(self):
        self.answers = [RuntimeError("sensitive")]
        self.assertNotIn("sensitive", str(self.send("Hello", code=502)))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.closed, 1)

    def test_bad_key(self):
        self.send("Hello", code=400, key=None)
        self.factory.assert_not_called()


if __name__ == "__main__":
    unittest.main()
