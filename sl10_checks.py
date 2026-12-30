"""Fresh databases and fake transport, using SL08 fixtures."""
import unittest
import sl08_checks
from sophrometis_light import VerificationReport


class Policy(sl08_checks.Integration):
    def test_new_indirect_prompts(self):
        for key, value, q in [
            ("pet", "Nimbus", "Choose a collar for Nimbus"),
            ("editor", "Emacs", "Suggest Emacs keybindings"),
            ("instrument", "Cello", "Which strings fit a Cello?"),
            ("city", "Athens", "Where am I based?"),
            ("drink", "Water", "Suggest my preferred beverage"),
            ("language", "Italian", "Write in my preferred tongue"),
        ]:
            with self.subTest(key=key):
                self.send(f"/remember {key} = {value}")
                self.assertEqual(self.send(q)["supplied_keys"],[key])

    def test_ambiguous_value(self):
        self.send("/remember pet = Luna")
        self.send("/remember project = Luna")
        self.assertEqual(self.send("Choose a collar for Luna")["supplied_keys"], [])

    def test_weak_matches(self):
        self.send("/remember pet = Rose")
        self.send("/remember passcode = SecretWord")
        for q in ["Rose is a flower", "Choose a toy for Rosemary", "Choose a toy for rose",
                  "Suggest plugins for SecretWord", "Find a toy for SecretWord", "Which beverages exist?"]:
            with self.subTest(q=q):
                self.assertFalse(self.send(q)["supplied_keys"])

    def test_changed_and_deleted_value(self):
        self.send("/remember pet = Nimbus")
        self.send("/correct pet = Atlas")
        self.assertFalse(self.send("Toys for Nimbus")["supplied_keys"])
        self.assertEqual(self.send("Toys for Atlas")["supplied_keys"], ["pet"])
        self.send("/forget pet")
        self.assertFalse(self.send("Toys for Atlas")["supplied_keys"])
        self.assertFalse(self.payload()["prior_turns"])

    def test_revoke_cue(self):
        self.send("/remember city = Milan")
        self.send("/forget city")
        self.assertFalse(self.send("Where do I live?")["supplied_keys"])

    def test_local_exact(self):
        self.answers=["Your scooter is red."]
        r=self.send("My scooter is red.")
        self.assertEqual(r["sophrometis"]["local_supported"],1)
        self.assertEqual(len(self.calls),1)
        self.assertIn("current message",r["context_notice"])

    def test_no_partial_support(self):
        for q,a in [("My scooter is red?", "Your scooter is red."),
                    ("My scooter is red.", "Your scooter is red and expensive."),
                    ("My scooter is red.", "Your scooter is RED."),
                    ("My scooter is red. Or is it?", "Your scooter is red.")]:
            with self.subTest(q=q,a=a):
                self.answers=[a,'{"supported":false}']
                r=self.send(q)
                self.assertEqual(r["sophrometis"]["local_supported"],0)
                self.assertEqual(r["sophrometis"]["unsupported_count"],1)

    def test_conflicting_store(self):
        self.send("/remember scooter = blue")
        self.answers=["Your scooter is red.",'{"supported":false}']
        self.assertEqual(self.send("My scooter is red.")["sophrometis"]["local_supported"],0)

    def test_plain_failure(self):
        self.answers=["Your dog is green.", "bad", "bad"]
        r=self.send("Tell me about myself")
        self.assertIn("incomplete",r["context_notice"])
        self.assertIn("green",r["reply"])

    def test_plain_question(self):
        self.answers=["Your dog is green?"]
        self.send("Hello")
        self.assertEqual(len(self.calls),1)

    def test_ordinary_feedback(self):
        for answer in ("Your answer is correct.", "Your draft is ready.", "Your code is valid."):
            with self.subTest(answer=answer):
                self.calls.clear()
                self.answers=[answer]
                self.send("Check this")
                self.assertEqual(len(self.calls),1)

    def test_invalid_counts(self):
        for count in (-1,True,2):
            with self.assertRaises(ValueError):
                VerificationReport(detected=1,supported=1,local_supported=count)


if __name__=="__main__":
    suite=unittest.TestSuite(Policy(name) for name in Policy.__dict__ if name.startswith("test_"))
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
