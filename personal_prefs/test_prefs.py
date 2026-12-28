"""Exercise the local preference lifecycle with synthetic prompts and a fresh DB per test."""

from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import detect, prefs
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import detect, prefs


A, B, C = (c * 64 for c in "abc")
WEAK = "我喜欢简短回答"
BRIEF = detect.TEMPLATES["response_length", "brief"]
DETAILED = detect.TEMPLATES["response_length", "detailed"]
CHINESE = detect.TEMPLATES["response_language", "zh"]
QUESTION = "请说明云是怎样形成的"


class PreferenceTests(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        db = tmp / "local.db"
        self.enterContext(patch.object(prefs, "DB", db))
        connect = sqlite3.connect

        def local_only(database, *args, **kwargs):
            self.assertEqual(Path(database), db)
            return connect(database, *args, **kwargs)

        self.enterContext(patch.object(sqlite3, "connect", local_only))
        network = self.enterContext(patch("socket.socket", side_effect=AssertionError("network disabled")))
        self.addCleanup(network.assert_not_called)

    def stage(self, turn, project, prompt, session="s"):
        rows = detect.scan(prompt)
        self.assertTrue(rows, prompt)
        self.assertTrue(prefs.stage(session, turn, "", []))
        self.assertTrue(prefs.stage(session, turn, project, rows))

    def submit(self, turn, project, prompt, session="s"):
        self.stage(turn, project, prompt, session)
        return prefs.finish(session, turn)

    def single(self):
        items = prefs.list_items()
        self.assertEqual(len(items), 1, items)
        return items[0]

    def test_github_delivery_is_deduplicated_and_correctable_across_projects(self):
        self.submit('one', A, '所有项目完成后都自动推送到 GitHub')
        first = self.single()
        self.assertEqual((first['status'], first['scope'], first['stance']), ('active', '通用', 'auto'))
        self.submit('two', B, '今后每个项目交付后自动上传到Github')
        self.assertEqual(self.single()['id'], first['id'])
        self.assertEqual(self.single()['projects'], 2)
        self.assertEqual(prefs.pending_count(), 1)
        context = prefs.context('请审查代码')
        self.assertIn(first['text'], context)
        self.assertIn('偏好不构成操作授权', context)
        self.submit('three', C, '以后所有项目都不自动推送到 GitHub')
        self.assertEqual(self.single()['id'], first['id'])
        self.assertEqual(self.single()['stance'], 'no_auto')
        self.assertNotIn(first['text'], prefs.context(QUESTION))
        self.assertEqual(prefs.pending_count(), 1)

    def test_only_three_distinct_projects_promote_a_candidate(self):
        self.stage("one", A, WEAK)
        self.assertEqual(prefs.list_items(), [])
        self.assertFalse(prefs.finish("s", "one"))
        self.assertFalse(self.submit("two", A, WEAK, session="other"))
        self.assertEqual(self.single()["projects"], 1)
        self.assertFalse(self.submit("three", B, WEAK))
        candidate = self.single()
        self.assertEqual((candidate["status"], candidate["projects"]), ("candidate", 2))
        self.assertEqual(candidate["sync"], "local")
        self.assertNotIn(BRIEF, prefs.context(QUESTION))
        self.assertTrue(self.submit("four", C, WEAK))
        active = self.single()
        self.assertEqual((active["status"], active["projects"]), ("active", 3))
        self.assertEqual(active["sync"], "pending")
        self.assertFalse(active["manual"])
        self.assertIn(BRIEF, prefs.context(QUESTION))

    def test_stop_is_idempotent_and_correction_reuses_the_mirror_id(self):
        self.assertTrue(self.submit("one", A, "以后回答简短一些"))
        first = self.single()
        self.assertFalse(prefs.finish("s", "one"))
        self.assertFalse(prefs.stage("s", "one", B, detect.scan("以后回答详细些")))
        self.assertEqual(first, self.single())
        self.assertTrue(self.submit("two", B, "以后回答详细些"))
        updated = self.single()
        self.assertEqual(updated["id"], first["id"])
        self.assertEqual((updated["text"], updated["projects"]), (DETAILED, 1))
        self.assertEqual(prefs.pending_count(), 1)

    def test_stage_does_not_persist_untrusted_text_or_raw_session_identifiers(self):
        row, = detect.scan("以后回答简短一些")
        session, turn = "synthetic-session", "synthetic-turn"
        self.assertFalse(prefs.stage(session, turn, "synthetic-project", [row]))
        rows = [dict(row, text="synthetic-text", reason="synthetic-reason"),
                dict(row, scope="synthetic-scope"), dict(row, topic="synthetic-topic")]
        self.assertTrue(prefs.stage(session, turn, A, rows))
        with closing(sqlite3.connect(prefs.DB)) as db:
            self.assertNotIn("synthetic-", "\n".join(db.iterdump()))
        self.assertTrue(prefs.finish(session, turn))
        self.assertEqual(self.single()["text"], BRIEF)
        self.assertNotIn("synthetic-", repr(prefs.list_items()))

    def test_confirmed_candidate_wins_over_automatic_conflicts(self):
        self.submit("one", A, WEAK)
        item = self.single()
        key = prefs.save(item["text"], item["scope"], item_id=item["id"])
        self.assertEqual(key, item["id"])
        self.assertTrue(self.single()["manual"])
        self.submit("two", B, "以后回答详细些")
        for index, project in enumerate((A, B, C)):
            self.submit(f"auto-{index}", project, "我喜欢详细回答")
        context = prefs.context(QUESTION)
        self.assertIn(BRIEF, context)
        self.assertNotIn(DETAILED, context)
        self.assertEqual([i["id"] for i in prefs.list_items() if i["status"] == "active"], [key])

    def test_cancel_only_discards_pending_data_for_this_session_and_turn(self):
        self.stage("one", A, "以后回答详细些")
        self.stage("one", B, "以后用中文回答", session="other")
        self.assertTrue(prefs.stage("s", "one", "", [], cancel=True))
        self.assertFalse(prefs.finish("s", "one"))
        self.assertEqual(prefs.list_items(), [])
        self.assertTrue(prefs.finish("other", "one"))
        self.assertEqual(self.single()["text"], CHINESE)

    def test_cancel_allows_replacement_in_same_turn(self):
        self.stage("one", A, "以后用中文回答")
        prefs.stage("s", "one", "", [], cancel=True)
        self.submit("one", A, "以后回答简短一些")
        self.assertEqual(self.single()["text"], BRIEF)

    def test_skip_blocks_followups_only_until_end_of_turn(self):
        self.stage("one", A, "以后回答详细些")
        prefs.stage("s", "one", "", [], skip=True)
        self.assertFalse(prefs.stage("s", "one", "", []))
        self.assertFalse(prefs.finish("s", "one"))
        self.assertEqual(prefs.list_items(), [])
        self.assertTrue(self.submit("two", A, "以后用中文回答"))
        self.assertEqual(self.single()["text"], CHINESE)

    def test_pause_hides_existing_preferences_and_drops_pending_observations(self):
        key = prefs.save(BRIEF, "通用")
        self.assertIsInstance(key, str)
        self.stage("one", A, "以后用中文回答")
        prefs.set_enabled(False)
        self.assertFalse(prefs.enabled())
        self.assertFalse(prefs.context(QUESTION))
        prefs.set_enabled(True)
        self.assertTrue(prefs.enabled())
        prefs.finish("s", "one")
        self.assertEqual(self.single()["id"], key)
        self.assertIn(BRIEF, prefs.context(QUESTION))

    def test_removed_preference_stays_hidden_across_new_weak_evidence(self):
        self.submit("one", A, "以后回答简短一些")
        self.assertIn(BRIEF, prefs.context(QUESTION))
        prefs.remove(self.single()["id"])
        self.assertEqual(prefs.ignored_count(), 1)
        for index, project in enumerate((A, B, C)):
            self.submit(f"weak-{index}", project, WEAK)
            self.assertEqual(prefs.list_items(), [])
        self.assertNotIn(BRIEF, prefs.context(QUESTION))
        self.assertEqual(prefs.ignored_count(), 1)

    def test_specific_scope_overrides_only_its_own_topic(self):
        self.submit("one", A, "以后技术问题给我详细解释")
        self.submit("two", A, "以后回答简短一些")
        self.submit("three", A, "以后用中文回答")
        technical = prefs.context("请解释这个技术问题")
        self.assertIn(DETAILED, technical)
        self.assertNotIn(BRIEF, technical)
        self.assertIn(CHINESE, technical)
        general = prefs.context(QUESTION)
        self.assertIn(BRIEF, general)
        self.assertNotIn(DETAILED, general)
        self.assertIn(CHINESE, general)


if __name__ == "__main__":
    unittest.main()
