"""Bounded content retries, retained payloads, explicit one-shot recovery and privacy."""
import json
import time
import unittest
from unittest.mock import Mock,patch
import test_parity_learning as test_learning
from dsh_prefs import learning,llm,prefs,queue_review,service


class QueueReviewTests(unittest.TestCase):
    setUp=test_learning.LearningTests.setUp
    add=test_learning.LearningTests.add

    def row(self,jid):
        with prefs._db() as db:return dict(db.execute('SELECT * FROM learning_jobs WHERE id=?',(jid,)).fetchone())

    def fail(self,jid,reason='invalid_evidence',detail='evidence_not_exact'):
        with prefs._db(True) as db:db.execute('UPDATE learning_jobs SET next_attempt=0 WHERE id=?',(jid,))
        return learning.drain_once(job_id=jid,extractor=Mock(side_effect=llm.ModelError(reason,detail=detail)))

    def held(self):
        jid=self.add()
        for _ in range(3):self.fail(jid)
        return jid

    def test_three_content_failures_retain_payload_and_stop_model_calls(self):
        jid=self.add();payload=self.row(jid)['payload']
        for attempt in range(1,4):
            self.fail(jid)
            row=self.row(jid)
            self.assertEqual(row['status'],'review' if attempt==3 else 'retry')
            self.assertEqual((row['payload'],row['attempts']),(payload,attempt))
        model=Mock()
        for _ in range(5):self.assertEqual(learning.drain_once(extractor=model),0)
        model.assert_not_called()
        with prefs._db() as db:
            summary=queue_review.summary(db)
            self.assertEqual(summary['reviewCount'],1)
            self.assertEqual(summary['reviewItems'][0]['detail'],'evidence_not_exact')
            self.assertNotIn('payload',json.dumps(summary))
        self.add('other',session='other')
        self.assertEqual(learning.drain_once(extractor=lambda _:[]),1)

    def test_transport_failures_never_become_content_holds(self):
        jid=self.add()
        for _ in range(5):self.fail(jid,reason='timeout')
        self.assertEqual(self.row(jid)['status'],'retry')

    def test_different_failure_resets_content_streak(self):
        jid=self.add();self.fail(jid);self.fail(jid);self.fail(jid,'timeout');self.fail(jid)
        self.assertEqual(self.row(jid)['status'],'retry')
        with prefs._db() as db:
            self.assertEqual(db.execute('SELECT consecutive FROM learning_failures WHERE job=?',(jid,)).fetchone()[0],1)

    def test_alternating_content_errors_also_reach_the_limit(self):
        jid=self.add()
        for reason in ('invalid_evidence','invalid_reply','lost_condition'):self.fail(jid,reason)
        self.assertEqual(self.row(jid)['status'],'review')

    def test_manual_retry_is_single_task_single_content_attempt_and_idempotent(self):
        jid=self.held();other=self.add('other',session='other')
        with patch.object(service,'start',return_value=True):
            queue_review.retry(jid);queue_review.retry(jid)
        self.assertEqual(self.row(jid)['attempts'],3)
        self.fail(jid)
        self.assertEqual((self.row(jid)['status'],self.row(jid)['attempts']),('review',4))
        self.assertEqual(self.row(other)['attempts'],0)

    def test_manual_retry_honors_auth_cooldown_and_pause(self):
        jid=self.held()
        with prefs._db(True) as db:
            learning.retry_failure(db,llm.ModelError('auth_error'),'auth_error',3600,'extraction')
        with patch.object(service,'start',return_value=True):queue_review.retry(jid)
        model=Mock();self.assertEqual(learning.drain_once(extractor=model),0);model.assert_not_called()
        prefs.set_enabled(False)
        with self.assertRaisesRegex(ValueError,'extraction_paused'):queue_review.retry(jid)

    def test_success_clears_failure_metadata(self):
        jid=self.held()
        with patch.object(service,'start',return_value=True):queue_review.retry(jid)
        self.assertEqual(learning.drain_once(job_id=jid,extractor=lambda _:[]),1)
        with prefs._db() as db:
            self.assertFalse(db.execute('SELECT 1 FROM learning_failures WHERE job=?',(jid,)).fetchone())
        self.assertEqual(self.row(jid)['status'],'done')

    def test_cancellation_erases_review_payload_and_prevents_retry(self):
        jid=self.held();learning.finish_turn('main','one',completed=False)
        self.assertIsNone(self.row(jid)['payload'])
        with self.assertRaisesRegex(ValueError,'invalid'):queue_review.retry(jid)

    def test_stale_lease_cannot_accumulate_failures(self):
        jid=self.add()
        def lost(_):
            with prefs._db(True) as db:db.execute('UPDATE learning_jobs SET lease=lease+1 WHERE id=?',(jid,))
            raise llm.ModelError('invalid_evidence',detail='evidence_not_exact')
        learning.drain_once(extractor=lost)
        with prefs._db() as db:self.assertFalse(db.execute('SELECT 1 FROM learning_failures WHERE job=?',(jid,)).fetchone())

    def test_legacy_hold_only_migrates_content_failures_and_keeps_attempts(self):
        jid=self.add();other=self.add('other',session='other')
        with prefs._db(True) as db:
            db.execute("DELETE FROM learning_meta WHERE key='content_review_v1'")
            db.execute("UPDATE learning_jobs SET status='retry',attempts=11,reason='invalid_evidence' WHERE id=?",(jid,))
            db.execute("UPDATE learning_jobs SET status='retry',attempts=11,reason='rate_limited' WHERE id=?",(other,))
            queue_review.migrate_legacy(db);queue_review.migrate_legacy(db)
        self.assertEqual((self.row(jid)['status'],self.row(jid)['attempts']),('review',11))
        self.assertEqual(self.row(other)['status'],'retry')

    def test_validation_details_preserve_strict_evidence_check(self):
        from test_parity_llm import result,SID,SOURCE
        with self.assertRaises(llm.ModelError) as caught:
            llm.validate(dict(preferences=[result(evidence='经过模型改写的证据')]),[dict(id=SID,text=SOURCE)])
        self.assertEqual((caught.exception.reason,caught.exception.detail),('invalid_evidence','evidence_not_exact'))
        self.assertEqual(llm.ModelError('invalid_evidence',detail='private-text').detail,'')


if __name__=='__main__':unittest.main()
