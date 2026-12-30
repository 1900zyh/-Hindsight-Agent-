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

    def test_local_only_can_be_applied_and_removed_without_creating_a_sync_request(self):
        key = prefs.save('归档目录用 ./fixture', '摄影|相机', local_only=True, require_new=True)
        item = self.single()
        self.assertEqual(item['id'], key)
        self.assertTrue(item['local_only'])
        self.assertEqual(item['sync'], 'local')
        self.assertIn('./fixture', prefs.context('相机设置'))
        self.assertNotIn('./fixture', prefs.context('怎样写论文'))
        self.assertEqual(prefs.pending_count(), 0)
        with self.assertRaisesRegex(ValueError, '仅本机'), prefs._db(True) as db:
            prefs._queue(db, key, '摄影', '应拦截的短句')
        prefs.remove(key, expected_updated=item['updated'])
        self.assertEqual(prefs.pending_count(), 0)
        self.assertEqual(prefs.list_items(), [])

    def test_switch_to_local_only_queues_removal_by_id_never_the_new_text(self):
        key = prefs.save('测试样式甲', '示例', require_new=True)
        first = self.single()
        self.assertFalse(first['local_only'])
        prefs.save('测试样式乙', '示例', key, local_only=True, expected_updated=first['updated'])
        with closing(sqlite3.connect(prefs.DB)) as db:
            self.assertEqual(db.execute('SELECT id,action,scope,text FROM outbox').fetchall(),
                             [(key, 'remove', '', '')])
        item = self.single()
        self.assertEqual(item['sync'], 'local')
        prefs.save('测试样式丙', '示例', key, expected_updated=item['updated'])
        with closing(sqlite3.connect(prefs.DB)) as db:
            self.assertEqual(db.execute('SELECT id,action,scope,text FROM outbox').fetchall(),
                             [(key, 'upsert', '示例', '测试样式丙')])
        self.assertFalse(self.single()['local_only'])

    def test_stale_save_and_remove_are_rejected_before_mutating(self):
        key = prefs.save('手动选择甲', '示例', require_new=True)
        first = self.single()
        prefs.save('手动选择乙', '示例', key, expected_updated=first['updated'])
        second = self.single()
        self.assertNotEqual(first['updated'], second['updated'])
        error = '^偏好已更改，请刷新后重试。$'
        for _ in range(2):
            before = prefs.DB.read_bytes()
            with self.assertRaisesRegex(ValueError, error):
                prefs.save('不应保存', '示例', key, local_only=True, expected_updated=first['updated'])
            with self.assertRaisesRegex(ValueError, error):
                prefs.remove(key, expected_updated=first['updated'])
            self.assertEqual(prefs.DB.read_bytes(), before)
            if prefs.list_items():
                self.assertEqual(self.single(), second)
                prefs.remove(key, expected_updated=second['updated'])
        self.assertEqual(prefs.list_items(), [])

    def test_require_new_cannot_claim_duplicate_or_replace_active_or_candidate(self):
        self.submit('one', A, WEAK)
        candidate = self.single()
        for text in (BRIEF, DETAILED):
            with self.assertRaises(ValueError):
                prefs.save(text, '通用', require_new=True)
            self.assertEqual(self.single(), candidate)
        self.submit('two', B, '以后回答简短一些')
        active = self.single()
        for text in (BRIEF, DETAILED):
            with self.assertRaises(ValueError):
                prefs.save(text, '通用', require_new=True)
        with self.assertRaises(ValueError):
            prefs.save('新值', '通用', active['id'], require_new=True)
        self.assertEqual(self.single(), active)
        # Existing non-web callers retain their original upsert behavior.
        self.assertEqual(prefs.save(BRIEF, '通用'), active['id'])
        self.assertTrue(self.single()['manual'])

    def test_migration_keeps_pending_queue_staged_recognition_and_votes(self):
        self.submit('one', A, WEAK)
        key = prefs.save('格式示例', '测试')
        self.stage('two', B, WEAK)
        with closing(sqlite3.connect(prefs.DB)) as db:
            # A disposable v1 fixture with an interrupted user turn.
            db.executescript('DROP TABLE local_items; PRAGMA user_version=1;')
            queued = db.execute('SELECT * FROM outbox').fetchall()
            before = db.execute('SELECT * FROM recognition').fetchall()
        self.assertTrue(before)
        self.assertEqual(len(prefs.list_items()), 2)
        with closing(sqlite3.connect(prefs.DB)) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone(), (2,))
            self.assertEqual(db.execute('SELECT * FROM recognition').fetchall(), before)
            self.assertEqual(db.execute('SELECT * FROM outbox').fetchall(), queued)
        prefs.finish('s', 'two')
        items = prefs.list_items()
        self.assertEqual(next(i['projects'] for i in items if i['status'] == 'candidate'), 2)
        self.assertEqual(next(i['sync'] for i in items if i['id'] == key), 'pending')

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
