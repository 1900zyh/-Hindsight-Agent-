"""Synthetic failures must retain work without blocking unrelated ready jobs."""
import time
import unittest
from unittest.mock import Mock, patch

import test_parity_learning as test_learning
from dsh_prefs import comparison, learning, llm, manual, prefs


class RetryPolicyTests(unittest.TestCase):
    setUp = test_learning.LearningTests.setUp
    add = test_learning.LearningTests.add

    def test_transient_failure_keeps_ciphertext_and_allows_next_job(self):
        for reason in ('timeout','transport_error','http_error','invalid_reply'):
            with self.subTest(reason=reason):
                jid=self.add(reason,session=reason)
                with prefs._db() as db:
                    payload=db.execute('SELECT payload FROM learning_jobs WHERE id=?',(jid,)).fetchone()[0]
                failure=llm.ModelError(reason,phase='response_headers',http_status=503)
                self.assertEqual(learning.drain_once(job_id=jid,extractor=Mock(side_effect=failure)),0)
                with prefs._db() as db:
                    row=db.execute('SELECT * FROM learning_jobs WHERE id=?',(jid,)).fetchone()
                    self.assertEqual((row['status'],row['payload'],row['attempts']),('retry',payload,1))
                    self.assertGreater(row['next_attempt'],time.time())
                    meta=dict(db.execute('SELECT * FROM learning_meta'))
                    self.assertNotIn('api_not_before',meta)
                    self.assertEqual(meta['last_error_phase'],'response_headers')
                self.add(reason+'-next',session=reason+'-next')
                self.assertEqual(learning.drain_once(extractor=lambda _:[]),1)

    def test_ready_job_precedes_due_retry_and_retry_eventually_runs(self):
        first=self.add(session='first')
        learning.drain_once(extractor=Mock(side_effect=llm.ModelError('timeout')))
        second=self.add('two',session='first',age=1)
        with prefs._db(True) as db:
            db.execute('UPDATE learning_jobs SET next_attempt=0 WHERE id=?',(first,))
        selected=[]
        self.assertEqual(learning.drain_once(extractor=lambda rows:selected.extend(r['id'] for r in rows) or []),1)
        self.assertIn(second,selected)
        self.assertNotIn(first,selected)
        self.assertEqual(learning.drain_once(extractor=lambda _:[]),1)

    def test_auth_and_retry_after_remain_shared(self):
        for reason in ('rate_limited','auth_error','credential_error'):
            with self.subTest(reason=reason):
                with prefs._db(True) as db:
                    db.execute("DELETE FROM learning_meta WHERE key='api_not_before'")
                jid=self.add(reason,session=reason)
                learning.drain_once(job_id=jid,extractor=Mock(side_effect=llm.ModelError(reason,120)))
                self.add(reason+'-next',session=reason+'-next')
                model=Mock()
                self.assertEqual(learning.drain_once(extractor=model),0)
                model.assert_not_called()
                with prefs._db() as db:
                    self.assertGreater(float(dict(db.execute('SELECT * FROM learning_meta'))['api_not_before']),time.time()+110)

    def test_migration_only_releases_identified_legacy_transport_lock(self):
        for reason in ('transport_error','http_error','timeout','rate_limited','auth_error','credential_error',''):
            with self.subTest(reason=reason),prefs._db(True) as db:
                db.execute("DELETE FROM learning_meta WHERE key IN ('retry_policy_v2','last_error')")
                if reason:db.execute("INSERT INTO learning_meta VALUES ('last_error',?)",(reason,))
                db.execute("INSERT OR REPLACE INTO learning_meta VALUES ('api_not_before',?)",(str(time.time()+300),))
                learning._ensure(db)
                locked=bool(db.execute("SELECT 1 FROM learning_meta WHERE key='api_not_before'").fetchone())
                self.assertEqual(locked,reason not in ('transport_error','http_error','timeout'))

    def test_stale_failure_cannot_install_a_shared_lock(self):
        jid=self.add()
        def fail(_):
            with prefs._db(True) as db:
                db.execute("UPDATE learning_jobs SET lease=lease+1 WHERE id=?",(jid,))
            raise llm.ModelError('rate_limited',600)
        learning.drain_once(extractor=fail)
        with prefs._db() as db:
            self.assertFalse(db.execute("SELECT 1 FROM learning_meta WHERE key='api_not_before'").fetchone())

    def test_success_does_not_erase_a_new_shared_cooldown(self):
        self.add()
        def succeed(_):
            with prefs._db(True) as db:
                learning.retry_failure(db,llm.ModelError('rate_limited'),'rate_limited',120,'comparison_sweep')
            return []
        self.assertEqual(learning.drain_once(extractor=succeed),1)
        with prefs._db() as db:
            self.assertGreater(float(dict(db.execute('SELECT * FROM learning_meta'))['api_not_before']),time.time()+110)


if __name__=='__main__':unittest.main()
