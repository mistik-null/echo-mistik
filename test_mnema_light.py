# SPDX-License-Identifier: Apache-2.0
import concurrent.futures
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from mnema_light import MnemaLight, MemoryConflict, MemoryInput, MemoryMissing


class LightMemoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = MnemaLight(self.root)

    def test_exact_value_survives_fresh_process(self):
        row = self.store.change("remember", "display name", "Αθηνά")
        code = ("import sys; from mnema_light import MnemaLight; "
                "print(MnemaLight(sys.argv[1]).recall('DISPLAY NAME')['value'])")
        result = subprocess.run([sys.executable, "-c", code, str(self.root)], check=True,
                                capture_output=True, text=True, cwd=Path(__file__).parent)
        self.assertEqual(result.stdout.strip(), row["value"])

    def test_recent_and_older_relevant_facts_across_old_cutoff(self):
        for i in range(1, 25):
            self.store.change("remember", f"convention {i:02}", f"value {i:02}")
        self.assertEqual(len(self.store.entries()), 24)
        newest_first = [f"convention {i:02}" for i in range(24, 0, -1)]
        _, recent = self.store.snapshot("What do you remember?", budget=4000)
        self.assertEqual([r["key"] for r in recent], newest_first)
        for i in (1, 19, 24):
            _, rows = self.store.snapshot(f"Explain convention {i:02}.", budget=4000)
            self.assertEqual(rows[0]["key"], f"convention {i:02}")
        _, unrelated = self.store.snapshot("Berlin weather", budget=4000)
        self.assertEqual([r["key"] for r in unrelated], newest_first)

    def test_small_store_supplies_every_fact_with_relevant_ones_first(self):
        for i in range(1, 13):
            self.store.change("remember", f"convention {i:02}", f"value {i:02}")
        self.store.change("remember", "forgotten", "gone")
        self.store.change("forget", "forgotten")
        _, rows = self.store.snapshot("Tell me about 03.")
        self.assertEqual(len(rows), 12)
        self.assertEqual(rows[0]["key"], "convention 03")
        self.assertEqual({r["key"] for r in rows}, {f"convention {i:02}" for i in range(1, 13)})

    def test_fact_limit_keeps_matching_facts_then_the_most_recent(self):
        self.store.change("remember", "allergy", "peanuts")
        for i in range(1, 21):
            self.store.change("remember", f"convention {i:02}", f"value {i:02}")
        _, rows = self.store.snapshot("Does my allergy matter here?", limit=12)
        self.assertEqual([r["key"] for r in rows], ["allergy"] + [f"convention {i:02}" for i in range(20, 9, -1)])

    def test_budget_keeps_matching_facts_then_the_most_recent(self):
        self.store.change("remember", "allergy", "peanuts")  # 14 characters
        for i in range(1, 6):
            self.store.change("remember", f"topic {i}", "x" * 13)  # 20 characters each
        _, rows = self.store.snapshot("Does my allergy matter here?", budget=54)
        self.assertEqual([r["key"] for r in rows], ["allergy", "topic 5", "topic 4"])

    def test_budget_counts_the_characters_of_keys_and_values_exactly(self):
        self.store.change("remember", "city", "Αθήνα")  # 9 characters, more bytes
        self.assertEqual(len(self.store.snapshot("Hello", budget=9)[1]), 1)
        self.assertEqual(self.store.snapshot("Hello", budget=8)[1], [])

    def test_fact_that_does_not_fit_leaves_room_for_a_shorter_older_one(self):
        self.store.change("remember", "allergy", "peanuts")
        self.store.change("remember", "essay", "x" * 100)
        self.store.change("remember", "name", "Ada")
        _, rows = self.store.snapshot("Hello", budget=30)
        self.assertEqual([r["key"] for r in rows], ["name", "allergy"])

    def test_correction_is_single_current_value_and_duplicate_is_idempotent(self):
        first = self.store.change("remember", " Editor ", "Vim")
        duplicate = self.store.change("remember", "EDITOR", "Vim")
        self.assertEqual(duplicate["revision"], first["revision"])
        with self.assertRaises(MemoryConflict):
            self.store.change("remember", "editor", "Kate")
        current = self.store.change("correct", "editor", "Kate", expected=first["revision"])
        self.assertGreater(current["revision"], first["revision"])
        self.assertEqual([r["value"] for r in self.store.entries()], ["Kate"])
        self.assertEqual(self.store.snapshot("editor")[1], [{"key":"editor", "value":"Kate"}])

    def test_dismissed_candidate_stays_dismissed_after_restart(self):
        epoch = self.store.generation()
        sample = {"key": "editor", "value": "Vim"}
        self.store.stage([sample], epoch)
        row, = self.store.proposals()
        self.store.dismiss(row["id"])
        restarted = MnemaLight(self.root)
        restarted.stage([{"key":"EDITOR","value":"  vim "}], epoch)
        self.assertEqual(restarted.proposals(), [])
        restarted.stage([{"key":"editor", "value":"Kate"}], epoch)
        self.assertEqual([r["value"] for r in restarted.proposals()], ["Kate"])

    def test_review_under_renamed_key_consumes_original_suggestion(self):
        candidate = {"key":"workspace tool", "value":"Vim"}
        self.store.stage([candidate], self.store.generation())
        proposal, = self.store.proposals()
        self.store.change("remember", "editor", "Vim", proposal_id=proposal["id"])
        self.store.stage([candidate], self.store.generation())
        self.assertEqual(self.store.proposals(), [])
        self.assertEqual(self.store.recall("editor")["value"], "Vim")

    def test_v1_store_upgrade_retains_data_and_lineage(self):
        original = self.store.change("remember","editor","Kate")
        with self.store.transaction(write=True) as db:
            db.execute("DROP TABLE resolved_proposals")
            db.execute("PRAGMA user_version=1")
        reopened = MnemaLight(self.root)
        self.assertEqual(reopened.recall("editor"), original)
        self.assertEqual(reopened.history("editor")[0]["revision"], original["revision"])
        reopened.stage([{"key":"font","value":"mono"}],reopened.generation())
        reopened.dismiss(reopened.proposals()[0]["id"])
        self.assertEqual(reopened.proposals(), [])

    def test_interrupted_transaction_does_not_replace_committed_value(self):
        self.store.change("remember","editor","Vim")
        script = (
            "import os, sqlite3, sys; "
            "db=sqlite3.connect(sys.argv[1]); "
            "db.execute('BEGIN IMMEDIATE'); "
            "db.execute(\"UPDATE facts SET value='uncommitted' WHERE key='editor'\"); "
            "os._exit(17)"
        )
        result = subprocess.run([sys.executable,"-c",script,str(self.store.path)],capture_output=True)
        self.assertEqual(result.returncode,17)
        reopened = MnemaLight(self.root)
        self.assertEqual(reopened.recall("editor")["value"],"Vim")
        self.assertEqual(len(reopened.history("editor")),1)

    def test_unknown_and_missing_corrections_never_create_a_fact(self):
        self.assertIsNone(self.store.recall("unknown"))
        for action in ("correct","forget"):
            with self.assertRaises(MemoryMissing):
                self.store.change(action, "unknown", "example")
        self.assertEqual(self.store.entries(), [])

    def test_tombstone_blocks_model_revival_but_allows_explicit_restore(self):
        self.store.change("remember", "editor", "Vim")
        epoch = self.store.generation()
        self.store.change("forget", "editor")
        self.store.stage([{"key":"editor","value":"Vim"}], epoch)
        self.store.stage([{"key":"EDITOR","value":"Vim"}], self.store.generation())
        restarted = MnemaLight(self.root)
        self.assertIsNone(restarted.recall("editor"))
        self.assertEqual(restarted.proposals(), [])
        self.assertEqual(restarted.snapshot("editor")[1], [])
        self.assertEqual(restarted.change("remember", "editor", "Kate")["value"], "Kate")

    def test_lineage_tracks_replacement_and_forgetting_without_old_values(self):
        for action, value in [("remember","OldValue"),("correct","NewValue"),("forget",None)]:
            last = self.store.change(action, "editor", value)
        again = self.store.change("forget", "editor")
        self.assertEqual(last["revision"], again["revision"])
        history = self.store.history("editor")
        self.assertEqual([r["action"] for r in history], ["remember","correct","forget"])
        self.assertEqual([r["previous"] for r in history], [None,history[0]["revision"],history[1]["revision"]])
        self.assertNotIn("OldValue", json.dumps(history))
        self.assertIsNone(self.store.lookup("editor")["value"])
        self.store.clear()
        self.assertEqual(self.store.history("editor"), [])

    def test_suggestions_require_review_and_preserve_provenance(self):
        self.store.stage([{"key":"editor","value":"Vim"}]*2, self.store.generation())
        self.assertEqual(self.store.entries(), [])
        proposal, = self.store.proposals()
        self.assertEqual(self.store.snapshot("editor")[1], [])
        row = self.store.change("remember", "editor", "Neovim", proposal_id=proposal["id"])
        self.assertEqual(row["source"], "confirmed conversation")
        self.assertEqual(self.store.proposals(), [])
        with self.assertRaises(MemoryMissing):
            self.store.change("remember", "editor", "old", proposal_id=proposal["id"])

    def test_competing_edits_cannot_both_win_the_same_revision(self):
        row = self.store.change("remember", "editor", "Vim")
        peer = MnemaLight(self.root)
        def edit(pair):
            store, value = pair
            try:
                return store.change("correct", "editor", value, expected=row["revision"])["value"]
            except MemoryConflict:
                return None
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            result = list(pool.map(edit, [(self.store,"Emacs"), (peer,"Kate")]))
        winners = [value for value in result if value]
        self.assertEqual(winners, [self.store.recall("editor")["value"]])

    def test_parallel_saves_of_distinct_keys_are_all_durable(self):
        def save(i):
            return self.store.change("remember", f"topic {i}", str(i))["revision"]
        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            versions = list(pool.map(save, range(30)))
        self.assertEqual(len(set(versions)), 30)
        self.assertEqual(len(MnemaLight(self.root).entries()), 30)

    def test_migration_quarantines_model_notes_and_never_replays_them(self):
        root = self.root / "previous"
        root.mkdir()
        memory_file = root / "echo_long_memory.json"
        dream_file = root / "echo_dreams.json"
        legacy = {"facts":["Old editor is Vim","Old editor is Kate"],"user_name":"Ada",
                  "summary":"Outdated biographical claim","sessions":3}
        original = json.dumps(legacy)
        memory_file.write_text(original)
        dream_file.write_text(json.dumps({"thoughts":[{"text":"An unverified dream","source":"reflection"}]}))
        db = MnemaLight(root)
        self.assertEqual(db.get_public_status()["sessions"], 3)
        self.assertEqual(db.get_public_status()["facts_count"], 0)
        self.assertEqual(db.snapshot("editor Ada claim dream")[1], [])
        self.assertEqual(len(db.proposals()), 3)
        self.assertEqual(db.dream_status()["dream_count"], 1)
        self.assertEqual(memory_file.read_text(), original)
        entry = next(r for r in db.proposals() if r["label"] == "name")
        db.change("remember", "name", entry["value"], proposal_id=entry["id"])
        second = MnemaLight(root)
        self.assertEqual(len(second.proposals()), 2)
        self.assertEqual(second.recall("name")["source"], "confirmed legacy")
        second.clear()
        self.assertFalse(memory_file.exists())
        self.assertFalse(dream_file.exists())
        self.assertEqual(MnemaLight(root).proposals(), [])

    def test_failed_migration_can_be_retried_without_partial_rows(self):
        root = self.root / "bad"; root.mkdir()
        legacy = root / "echo_long_memory.json"
        legacy.write_text("{", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "echo_long_memory"):
            MnemaLight(root)
        self.assertEqual(legacy.read_text(), "{")
        legacy.write_text(json.dumps({"facts":["one note"]}))
        self.assertEqual(len(MnemaLight(root).proposals()), 1)

    def test_stale_background_jobs_and_old_journal_stay_out_of_recall(self):
        start = self.store.generation()
        self.assertTrue(self.store.add_dream("Only in the journal", "reflection", start))
        self.assertEqual(self.store.snapshot("journal")[1], [])
        self.store.clear()
        self.assertFalse(self.store.add_dream("Late observation", "reflection", start))
        self.store.stage([{"key":"stale","value":"late"}],start)
        self.assertEqual(self.store.proposals(), [])
        self.assertEqual(self.store.dream_status()["dream_count"], 0)

    def test_data_folders_are_independent(self):
        self.store.change("remember", "name", "Ada")
        second = MnemaLight(self.root / "separate")
        self.assertIsNone(second.recall("name"))
        second.change("remember", "name", "Iris")
        self.assertEqual(self.store.recall("name")["value"], "Ada")

    def test_invalid_inputs_leave_revision_unchanged(self):
        for key, value in (("", "ok"), ("a=b", "ok"), ("k", ""), ("x"*81, "v"), ("key", "x"*501)):
            with self.assertRaises(MemoryInput):
                self.store.change("remember", key, value)
        self.assertEqual(self.store.generation(),0)


if __name__ == "__main__":
    unittest.main()
