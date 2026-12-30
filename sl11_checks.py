"""Preview scenario suite. Synthetic cases and no live requests."""
import unittest
from unittest.mock import patch
import sl08_checks


class Cases(sl08_checks.Integration):
    def city(self):
        self.send("/remember city = Helsinki")

    def test_scoped(self):
        self.city()
        self.send("/remember outside address = Secret")
        self.send("/remember pet = Mori")
        for q in ["What should I wear when I go outside today?", "Do I need an umbrella?", "Find a cafe near me"]:
            self.assertEqual(self.send(q)["supplied_keys"], ["city"])
            self.assertNotIn("Secret",str(self.payload()))

    def test_nonlocal(self):
        self.city()
        for q in ["Do I need a coat in Lima?", "Translate 'Do I need a coat?'", "Explain climate"]:
            self.assertFalse(self.send(q)["supplied_keys"])

    def test_followup(self):
        self.city()
        self.send("Do I need a coat?")
        self.assertFalse(self.send("And tomorrow?",sid="b")["supplied_keys"])
        self.assertEqual(self.send("And tomorrow?")["supplied_keys"],["city"])

    def test_forget(self):
        self.city()
        self.send("Do I need a coat?")
        self.send("/forget city")
        self.send("And tomorrow?")
        self.assertNotIn("Helsinki",str(self.payload()))

    def test_move(self):
        self.city()
        r=self.send("I moved from Helsinki to Porto.",key=None)
        self.assertIn("/correct",r["reply"])
        self.factory.assert_not_called()
        self.assertIn("Helsinki",self.send("/recall city")["reply"])
        self.send("/correct city = Porto")
        self.send("Do I need a coat?")
        self.assertIn("Porto",str(self.payload()))
        self.assertNotIn("Helsinki",str(self.payload()))

    def test_ambiguous_location(self):
        self.city()
        self.send("/remember current city = Tokyo")
        self.assertFalse(self.send("What is the weather here?")["supplied_keys"])

    def test_contradiction(self):
        self.city()
        self.answers=["Your city is Lisbon."]
        r=self.send("Discuss my city")
        self.assertEqual(r["sophrometis"]["contradicted"],1)
        self.assertNotIn("Lisbon",r["reply"])
        self.assertIn("Helsinki",r["reply"])
        self.assertEqual(len(self.calls),1)
        self.send("Continue")
        self.assertNotIn("Lisbon",str(self.payload()))

    def test_match(self):
        self.city()
        self.answers=["Your city is Helsinki."]
        self.assertEqual(self.send("Discuss my city")["sophrometis"]["supported"],1)
        self.assertEqual(len(self.calls),1)

    def test_qualifier(self):
        self.city()
        for sentence in ["Your city is lovely.","Your city is not Lisbon.","Your city is Lisbon or Rome."]:
            self.answers=[sentence,'{"supported":false}']
            self.assertEqual(self.send("Discuss my city")["reply"],sentence)

    def test_unknown(self):
        self.answers=["Your pet is Echo.","bad","bad"]
        r=self.send("Discuss my pet")
        self.assertIn("Echo",r["reply"])
        self.assertIn("incomplete",r["context_notice"])
        self.send("Continue")
        self.assertNotIn("Your pet is Echo",str(self.payload()))
        self.assertIn("Discuss my pet",str(self.payload()))

    def test_failure(self):
        with patch("echo_app.sl10_policy.detect",side_effect=RuntimeError):
            self.answers=["Unverified sentence."]
            self.assertIn("Unverified",self.send("Question")["reply"])
        self.send("Next")
        self.assertNotIn("Unverified",str(self.payload()))

    def test_profiles(self):
        for q,mode,tokens,n in [("Hi","fast",256,1),("Tell me more","normal",1000,2),
                                ("Verify this","deep",1500,3)]:
            self.calls.clear()
            self.answers=["Your car is blue. Your dog is red. Your hat is green."]+['{"supported":false}']*3
            r=self.send(q)
            self.assertEqual(r["sophrometis"]["mode"],mode)
            self.assertEqual(self.calls[0]["max_completion_tokens"],tokens)
            self.assertEqual(r["sophrometis"]["judge_calls"],n)

    def test_conflicting_input(self):
        self.city()
        self.answers=["Your city is Riga."]
        self.assertIn("/correct",self.send("My city is Riga.")["reply"])
        self.assertIn("Helsinki",self.send("/recall city")["reply"])


if __name__=="__main__":
    suite=unittest.TestSuite(Cases(name) for name in Cases.__dict__ if name.startswith("test_"))
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
