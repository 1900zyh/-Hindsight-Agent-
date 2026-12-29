"""Queue, ordering and lifecycle tests with fresh isolated stores."""
import base64
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import learning, llm, prefs

TEXT = '今后每次交付都附上复现步骤。'
PREF = '交付时附上复现步骤。'
A, B, C = (x * 64 for x in 'abc')


def answer(messages, *, topic='delivery_steps', text=PREF, explicit=True, action='upsert'):
    return [dict(source_id=m['id'], topic=topic, scope='通用', text=text,
                 evidence=m['text'], explicit=explicit, action=action) for m in messages]


class LearningTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(prefs, 'DB', folder / 'test.sqlite3'))
        self.enterContext(patch.object(learning, '_seal', lambda text: base64.b64encode(text.encode('utf8'))))
        self.enterContext(patch.object(learning, '_unseal', lambda blob: base64.b64decode(blob).decode('utf8')))
        self.enterContext(patch('socket.socket', side_effect=AssertionError('network disabled')))
        self.enterContext(patch.object(llm,'compare',side_effect=lambda rows,_:[dict(id=r['id'],match='',relation='distinct') for r in rows]))
        learning.configure(True)
        self.at = time.time() - 20

    def add(self, turn='one', project=A, text=TEXT, age=0, complete=True, session='main'):
        sid = learning.enqueue(session, turn, project, text, self.at + age, project_name='测试项目')
        if complete:
            learning.finish_turn(session, turn)
        return sid

    def process(self, **kwargs):
        return learning.drain_once(extractor=lambda messages: answer(messages, **kwargs))

    def test_novel_explicit_preference_becomes_active_and_usable_in_other_project(self):
        self.add()
        self.assertEqual(self.process(), 1)
        item, = prefs.list_items()
        self.assertEqual((item['text'], item['status'], item['projects']), (PREF, 'active', 1))
        self.assertIn(PREF, prefs.context('检查交付文件。'))
        self.assertEqual(prefs.pending_count(), 1)

    def test_no_network_before_turn_completion(self):
        self.add(complete=False)
        model = Mock()
        self.assertEqual(learning.drain_once(extractor=model), 0)
        model.assert_not_called()
        learning.finish_turn('main', 'one')
        self.assertEqual(self.process(), 1)

    def test_targeted_recovery_processes_only_selected_ready_job(self):
        first=self.add()
        second=self.add('two',age=1)
        self.assertEqual(learning.drain_once(job_id=second,extractor=answer),1)
        with prefs._db() as db:
            self.assertEqual(db.execute('SELECT status FROM learning_jobs WHERE id=?',(first,)).fetchone()[0],'ready')
            self.assertEqual(db.execute('SELECT status FROM learning_jobs WHERE id=?',(second,)).fetchone()[0],'done')

    def test_targeted_recovery_cannot_bypass_turn_cancellation_or_retry_wait(self):
        jid=self.add(complete=False)
        model=Mock(side_effect=AssertionError('not ready'))
        self.assertEqual(learning.drain_once(job_id=jid,extractor=model),0)
        learning.finish_turn('main','one')
        with prefs._db(True) as db:
            db.execute('UPDATE learning_jobs SET next_attempt=? WHERE id=?',(time.time()+120,jid))
        self.assertEqual(learning.drain_once(job_id=jid,extractor=model),0)
        learning.finish_turn('main','one',completed=False)
        self.assertEqual(learning.drain_once(job_id=jid,extractor=model),0)
        self.assertEqual(learning.drain_once(job_id='missing',extractor=model),0)
        model.assert_not_called()

    def test_targeted_recovery_respects_provider_wide_cooldown(self):
        jid=self.add()
        with prefs._db(True) as db:
            db.execute("INSERT INTO learning_meta VALUES ('api_not_before',?)",(str(time.time()+120),))
        model=Mock(side_effect=AssertionError('cooldown active'))
        self.assertEqual(learning.drain_once(job_id=jid,extractor=model),0)
        model.assert_not_called()

    def test_hook_and_scan_are_idempotent(self):
        first = self.add()
        again = learning.enqueue('main', 'one', A, TEXT, self.at, source='scan')
        self.assertEqual(first, again)
        self.process()
        self.add()
        self.assertEqual(self.process(), 0)
        self.assertEqual(learning.status()['counts']['done'], 1)

    def test_ordinary_taste_needs_three_independent_projects(self):
        for turn, project, expected in [('one', A, 'candidate'), ('two', A, 'candidate'),
                                         ('three', B, 'candidate'), ('four', C, 'active')]:
            self.add(turn, project, text='我喜欢交付附上复现步骤。')
            self.process(explicit=False)
            self.assertEqual(prefs.list_items()[0]['status'], expected)
        self.assertEqual(prefs.list_items()[0]['projects'], 3)

    def test_equivalent_novel_wording_counts_toward_same_candidate(self):
        values = ['项目交付时附上复现步骤。', '每个项目交付时都提供可复现的操作步骤。',
                  '每次交付时都附带复现操作步骤。']
        for index, (owner, value) in enumerate(zip((A,B,C), values)):
            self.add('paraphrase-' + str(index), owner, text='我喜欢交付附上复现步骤。')
            self.process(text=value, explicit=False)
        item, = prefs.list_items()
        self.assertEqual((item['status'], item['projects']), ('active', 3))

    def test_opposite_meanings_and_conditions_do_not_merge(self):
        self.assertFalse(learning._equivalent('交付时附上复现步骤。', '交付时省略复现步骤。'))
        self.assertFalse(learning._equivalent('交付时附上复现步骤。', '交付时附上复现步骤，除非明确要求省略。'))

    def test_cancelled_turn_cannot_be_revived_by_late_stop(self):
        self.add(complete=False)
        learning.finish_turn('main', 'one', completed=False)
        learning.finish_turn('main', 'one')
        self.assertEqual(self.process(), 0)
        self.assertEqual(prefs.list_items(), [])
        self.assertEqual(learning.status()['counts']['cancelled'], 1)

    def test_cancellation_during_model_request_discards_result(self):
        self.add()
        def cancel(messages):
            learning.finish_turn('main', 'one', completed=False)
            return answer(messages)
        learning.drain_once(extractor=cancel)
        self.assertEqual(prefs.list_items(), [])

    def test_pause_preserves_encrypted_pending_and_resume_processes_it(self):
        job=self.add()
        prefs.set_enabled(False)
        with prefs._db() as db:
            row=db.execute('SELECT * FROM learning_jobs WHERE id=?',(job,)).fetchone()
            self.assertEqual(row['status'],'paused')
            self.assertEqual(learning._unseal(row['payload']),TEXT)
        self.assertEqual(self.process(),0)
        prefs.set_enabled(True)
        self.assertEqual(self.process(), 1)
        self.assertEqual(prefs.list_items()[0]['status'],'active')

    def test_pause_preserves_retry_deadline_and_provider_cooldown(self):
        self.add()
        learning.drain_once(extractor=Mock(side_effect=llm.ModelError('rate_limited',120)))
        before=learning.status()['meta']['api_not_before']
        prefs.set_enabled(False)
        prefs.set_enabled(True)
        self.assertEqual(self.process(),0)
        self.assertEqual(learning.status()['meta']['api_not_before'],before)
        with prefs._db() as db:
            row=db.execute('SELECT status,next_attempt,reason FROM learning_jobs').fetchone()
            self.assertEqual((row['status'],row['reason']),('retry','rate_limited'))
            self.assertGreater(row['next_attempt'],time.time()+100)

    def test_completed_while_paused_becomes_ready_on_resume(self):
        self.add(complete=False)
        learning.configure(False)
        learning.finish_turn('main','one')
        learning.configure(True)
        self.assertEqual(self.process(),1)

    def test_unfinished_turn_remains_waiting_after_repeated_pause(self):
        self.add(complete=False)
        prefs.set_enabled(False)
        learning.configure(False)
        prefs.set_enabled(True)
        self.assertEqual(self.process(),0)
        learning.configure(True)
        self.assertEqual(self.process(),0)
        learning.finish_turn('main','one')
        self.assertEqual(self.process(),1)

    def test_cancellation_while_paused_is_never_resumed(self):
        self.add()
        prefs.set_enabled(False)
        learning.finish_turn('main','one',completed=False)
        prefs.set_enabled(True)
        learning.finish_turn('main','one')
        self.assertEqual(self.process(),0)
        self.assertEqual(prefs.list_items(), [])
        with prefs._db() as db:
            self.assertIsNone(db.execute('SELECT payload FROM learning_jobs').fetchone()[0])
            self.assertEqual(db.execute('SELECT count(*) FROM learning_suspensions').fetchone()[0],0)

    def test_stale_model_result_cannot_apply_after_pause_resume(self):
        self.add()
        def suspended(messages):
            prefs.set_enabled(False)
            prefs.set_enabled(True)
            return answer(messages)
        self.assertEqual(learning.drain_once(extractor=suspended),0)
        self.assertEqual(prefs.list_items(),[])
        self.assertEqual(learning.status()['counts'],{'retry':1})
        self.assertEqual(self.process(),1)

    def test_new_lease_prevents_pre_pause_result_overwriting_new_result(self):
        self.add()
        def suspended(messages):
            prefs.set_enabled(False)
            prefs.set_enabled(True)
            self.assertEqual(self.process(text='交付时附上完整复现步骤。'),1)
            return answer(messages)
        self.assertEqual(learning.drain_once(extractor=suspended),0)
        self.assertEqual(prefs.list_items()[0]['text'],'交付时附上完整复现步骤。')

    def test_pause_keeps_existing_manual_deletion_protection(self):
        self.add()
        self.process()
        self.add('history',age=1)
        prefs.set_enabled(False)
        prefs.remove(prefs.list_items()[0]['id'])
        prefs.set_enabled(True)
        self.process()
        self.assertEqual(prefs.list_items(),[])

    def test_history_cannot_overwrite_newer_preference(self):
        self.add(age=10)
        self.process()
        self.add('older', text='以前偏好省略复现步骤。', age=0)
        self.process(text='交付时省略复现步骤。')
        self.assertEqual(prefs.list_items()[0]['text'], PREF)

    def test_manual_deletion_is_not_resurrected_by_backfill(self):
        self.add()
        self.process()
        prefs.remove(prefs.list_items()[0]['id'])
        self.add('history', age=1)
        self.process()
        self.assertEqual(prefs.list_items(), [])

    def test_manual_confirmation_protects_against_automatic_conflict(self):
        self.add()
        self.process()
        item = prefs.list_items()[0]
        prefs.save(item['text'], item['scope'], item_id=item['id'])
        self.add('new', text='我喜欢交付省略复现步骤。', age=30)
        self.process(text='交付时省略复现步骤。', explicit=False)
        self.assertEqual(prefs.list_items()[0]['text'], PREF)

    def test_explicit_correction_preserves_local_only_and_stable_id(self):
        brief = prefs.detect.TEMPLATES['response_length', 'brief']
        detailed = prefs.detect.TEMPLATES['response_length', 'detailed']
        item_id = prefs.save(brief, '通用', local_only=True)
        self.add(text='更正，以后回答详细些。', age=30)
        self.process(topic='response_length', text=detailed, action='correct')
        item, = prefs.list_items()
        self.assertEqual((item['id'], item['text'], item['local_only']), (item_id, detailed, True))
        self.assertEqual(prefs.pending_count(), 0)

    def test_retraction_removes_active_and_blocks_older_evidence(self):
        self.add()
        self.process()
        self.add('withdraw', text='撤回交付附步骤的长期偏好。', age=10)
        self.process(action='retract')
        self.assertEqual(prefs.list_items(), [])
        self.add('old', age=1)
        self.process()
        self.assertEqual(prefs.list_items(), [])

    def test_rate_limit_keeps_encrypted_payload_and_retries_same_model(self):
        self.add()
        model = Mock(side_effect=llm.ModelError('rate_limited', 120))
        self.assertEqual(learning.drain_once(extractor=model), 0)
        self.assertEqual(learning.status()['counts']['retry'], 1)
        with prefs._db() as db:
            row = db.execute('SELECT payload,reason,next_attempt FROM learning_jobs').fetchone()
            self.assertIsNotNone(row['payload'])
            self.assertEqual(row['reason'], 'rate_limited')
            self.assertGreater(row['next_attempt'], time.time() + 100)
        model.assert_called_once()

    def test_invalid_evidence_rolls_back_entire_batch(self):
        self.add()
        self.add('two', age=1)
        def invalid(messages):
            rows = answer(messages)
            rows[-1]['evidence'] = 'not in source'
            return rows
        self.assertEqual(learning.drain_once(extractor=invalid), 0)
        self.assertEqual(prefs.list_items(), [])
        self.assertEqual(prefs.pending_count(), 0)

    def test_provider_cooldown_also_holds_other_ready_messages(self):
        self.add()
        model = Mock(side_effect=llm.ModelError('rate_limited', 120))
        learning.drain_once(extractor=model)
        self.add('two', session='different-session')
        self.assertEqual(learning.drain_once(extractor=model), 0)
        model.assert_called_once()
        self.assertGreater(float(learning.status()['meta']['api_not_before']), time.time() + 100)

    def test_stale_processing_lease_is_recovered(self):
        self.add()
        with prefs._db(True) as db:
            db.execute("UPDATE learning_jobs SET status='running',lease=0")
        self.assertEqual(self.process(), 1)

    def test_queue_does_not_store_plain_source_or_raw_session_identifiers(self):
        self.add(complete=False)
        data = prefs.DB.read_bytes()
        self.assertNotIn(TEXT.encode('utf8'), data)
        self.assertNotIn(b'main', data)
        with prefs._db() as db:
            row = db.execute('SELECT session,turn FROM learning_jobs').fetchone()
            self.assertRegex(row['session'], '^[a-f0-9]{64}$')

    def test_chunked_message_can_only_create_candidates(self):
        self.assertGreater(len(TEXT * 1000), 7500)
        self.add(text=TEXT * 1000)
        for _ in range(5):
            self.process()
        self.assertTrue(prefs.list_items())
        self.assertEqual(prefs.list_items()[0]['status'], 'candidate')

    def test_status_contains_counts_but_no_message_text(self):
        self.add()
        value = json.dumps(learning.status(), ensure_ascii=False)
        self.assertNotIn(TEXT, value)
        self.assertNotIn(PREF, value)
        self.assertIn('glm-4.7-flash', value)

    @unittest.skipUnless(os.name == 'nt', 'Windows DPAPI integration')
    def test_real_dpapi_round_trip(self):
        with patch.object(learning, '_seal', self._real_seal), patch.object(learning, '_unseal', self._real_unseal):
            blob = learning._seal(TEXT)
            self.assertNotIn(TEXT.encode('utf8'), blob)
            self.assertEqual(learning._unseal(blob), TEXT)

    _real_seal = staticmethod(learning._seal)
    _real_unseal = staticmethod(learning._unseal)


if __name__ == '__main__':
    unittest.main()
