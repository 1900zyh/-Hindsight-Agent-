"""Local save rejection is held for review using synthetic encrypted stores."""
import base64
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock,patch

from dsh_prefs import facts,learning,llm,manual,prefs,queue_review,service


class LocalValidationReviewTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(prefs,'DB',self.root/'preferences.sqlite3'))
        self.enterContext(patch.object(learning,'_seal',lambda t:base64.b64encode(t.encode('utf8'))))
        self.enterContext(patch.object(learning,'_unseal',lambda b:base64.b64decode(b).decode('utf8')))
        self.enterContext(patch('socket.socket',side_effect=AssertionError('network disabled')))
        self.enterContext(patch.object(service,'start',return_value=True))
        self.enterContext(patch.object(llm,'compare',side_effect=lambda rows,_:[dict(id=r['id'],match='',relation='distinct') for r in rows]))
        learning.configure(True)
        self.at=time.time()-60

    def add(self,turn='one'):
        job=learning.enqueue('session',turn,'a'*64,'以后交付附上复现步骤。',self.at,source='hook')
        learning.finish_turn('session',turn)
        return job

    def row(self,job,text='提到人时使用 @ 提及',**kwargs):
        return dict(source_id=job,topic='mention_style',scope='通用',text=text,
                    evidence='以后交付附上复现步骤。',explicit=True,action='upsert',**kwargs)

    def raw_job(self,job):
        with prefs._db() as db:return dict(db.execute('SELECT * FROM learning_jobs WHERE id=?',(job,)).fetchone())

    def hold(self,job,rows=None):
        rows=rows or [self.row(job)]
        return learning.drain_once(extractor=lambda _:rows)

    def test_local_rejection_is_review_and_never_creates_active_preference(self):
        job=self.add()
        self.assertEqual(self.hold(job),1)
        result=self.raw_job(job)
        self.assertEqual((result['status'],result['reason'],result['next_attempt']),('review','local_validation',0))
        self.assertEqual(prefs.list_items(),[])
        self.assertEqual(prefs.pending_count(),0)
        self.assertIsNotNone(result['payload'])

    def test_review_is_not_automatically_retried(self):
        job=self.add();self.hold(job)
        model=Mock(side_effect=AssertionError('no automatic retry'))
        for _ in range(5):self.assertEqual(learning.drain_once(extractor=model),0)
        self.assertEqual(self.raw_job(job)['attempts'],1)
        model.assert_not_called()

    def test_valid_rows_in_same_job_still_process(self):
        job=self.add()
        valid=dict(self.row(job,'交付时附复现步骤。'),topic='delivery_steps')
        self.hold(job,[self.row(job),valid])
        item,=prefs.list_items()
        self.assertEqual((item['text'],item['status']),('交付时附复现步骤。','active'))
        self.assertEqual(self.raw_job(job)['status'],'review')
        self.assertEqual(prefs.pending_count(),1)

    def test_one_bad_job_does_not_block_later_jobs(self):
        job=self.add();self.hold(job)
        other=self.add('two')
        self.assertEqual(learning.drain_once(extractor=lambda _:[dict(self.row(other,'回复先给结论。'),topic='response_style')]),1)
        self.assertEqual(self.raw_job(other)['status'],'done')

    def test_four_rejected_rows_are_all_preserved_encrypted(self):
        job=self.add()
        rows=[dict(self.row(job,'提到人时使用 @ 提及 '+str(i)),topic='mention_style_'+str(i)) for i in range(4)]
        self.hold(job,rows)
        with prefs._db() as db:
            saved=db.execute('SELECT detail,payload FROM learning_validation_reviews WHERE job=?',(job,)).fetchall()
            summary=queue_review.summary(db)
        self.assertEqual(len(saved),4)
        self.assertEqual(summary['reviewItems'][0]['entries'],4)
        for row in saved:
            self.assertEqual(row['detail'],'local_only_required')
            self.assertIn('text',json.loads(learning._unseal(row['payload'])))
        self.assertNotIn('提到人时'.encode(),prefs.DB.read_bytes())
        self.assertNotIn('提到人时',json.dumps(summary,ensure_ascii=False))

    def test_private_or_invalid_manual_text_is_not_saved_in_items(self):
        for text in ('password=synthetic-value','person@example.invalid','https://example.invalid/help','a'*121):
            job=self.add(str(len(text)))
            self.hold(job,[self.row(job,text)])
            self.assertEqual(self.raw_job(job)['status'],'review')
        self.assertEqual(prefs.list_items(),[])
        self.assertEqual(prefs.pending_count(),0)

    def test_missing_origin_stays_unverified_when_held(self):
        job=self.add()
        self.hold(job,[dict(self.row(job),verified=False,explicit=False)])
        with prefs._db() as db:
            row=db.execute('SELECT payload FROM learning_validation_reviews WHERE job=?',(job,)).fetchone()
        self.assertFalse(json.loads(learning._unseal(row[0]))['verified'])
        self.assertEqual(prefs.list_items(),[])

    def test_network_failures_still_retry_with_their_actual_reason(self):
        job=self.add()
        self.assertEqual(learning.drain_once(extractor=Mock(side_effect=llm.ModelError('transport_error'))),0)
        self.assertEqual(self.raw_job(job)['status'],'retry')
        self.assertEqual(self.raw_job(job)['reason'],'transport_error')
        with prefs._db() as db:
            self.assertEqual(queue_review.summary(db)['reviewCount'],0)
            self.assertEqual(db.execute("SELECT value FROM learning_meta WHERE key='last_error_stage'").fetchone()[0],'discovery')

    def test_origin_invalidation_clears_review_without_affecting_manual_preferences(self):
        existing=prefs.save('先给结论。','通用',local_only=True)
        job=self.add();self.hold(job)
        with prefs._db(True) as db:
            facts.ensure(db)
            facts.invalidate(db,job)
            self.assertEqual(queue_review.summary(db)['reviewCount'],0)
            self.assertEqual(db.execute('SELECT count(*) FROM learning_validation_reviews').fetchone()[0],0)
        self.assertEqual(prefs.list_items()[0]['id'],existing)

    def test_private_turn_cancellation_clears_review(self):
        job=self.add();self.hold(job)
        learning.finish_turn('session','one',completed=False)
        with prefs._db() as db:
            self.assertEqual(queue_review.summary(db)['reviewCount'],0)
            self.assertEqual(db.execute('SELECT count(*) FROM learning_validation_reviews').fetchone()[0],0)
        self.assertEqual(self.raw_job(job)['status'],'cancelled')

    def legacy(self,reason='processing_error',rows=None):
        job=self.add()
        with prefs._db(True) as db:
            facts.ensure(db)
            db.execute("UPDATE learning_jobs SET status='retry',reason=?,attempts=9,next_attempt=? WHERE id=?",(reason,time.time()+3600,job))
            db.execute('INSERT INTO fact_candidates VALUES (?,?)',(job,learning._seal(json.dumps(rows or [self.row(job)],ensure_ascii=False))))
            db.execute("INSERT OR REPLACE INTO learning_meta VALUES ('api_not_before',?)",(str(time.time()+2000),))
        return job

    def test_legacy_local_processing_error_is_migrated_without_model(self):
        job=self.legacy()
        with patch.object(llm,'extract',side_effect=AssertionError('migration calls model')),prefs._db(True) as db:
            queue_review.migrate_legacy(db)
        self.assertEqual(self.raw_job(job)['status'],'review')
        self.assertEqual(self.raw_job(job)['attempts'],9)

    def test_legacy_migration_preserves_other_failure_and_cooldown(self):
        job=self.legacy(reason='auth_error')
        with prefs._db(True) as db:
            before=db.execute("SELECT value FROM learning_meta WHERE key='api_not_before'").fetchone()[0]
            queue_review.migrate_legacy(db)
            self.assertEqual(db.execute("SELECT value FROM learning_meta WHERE key='api_not_before'").fetchone()[0],before)
        self.assertEqual(self.raw_job(job)['reason'],'auth_error')
        self.assertEqual(self.raw_job(job)['status'],'retry')

    def test_mixed_legacy_job_is_not_silently_discarded(self):
        job=self.legacy(rows=[self.row('synthetic'),self.row('synthetic','先给结论。')])
        with prefs._db(True) as db:queue_review.migrate_legacy(db)
        self.assertEqual(self.raw_job(job)['status'],'retry')

    def test_legacy_migration_is_idempotent(self):
        job=self.legacy()
        with prefs._db(True) as db:
            queue_review.migrate_legacy(db)
            queue_review.migrate_legacy(db)
            self.assertEqual(db.execute('SELECT count(*) FROM learning_validation_reviews WHERE job=?',(job,)).fetchone()[0],1)

    def test_manual_status_exposes_review_reason_and_no_plaintext(self):
        job=self.add();self.hold(job)
        status=manual.status()
        self.assertEqual(status['reviewCount'],1)
        self.assertEqual(status['reviewItems'][0]['detail'],'local_only_required')
        self.assertNotIn('提到人时',json.dumps(status,ensure_ascii=False))

    def test_explicit_retry_preserves_safety_and_returns_to_review(self):
        job=self.add();self.hold(job)
        queue_review.retry(job)
        self.assertEqual(self.raw_job(job)['status'],'ready')
        self.hold(job)
        self.assertEqual(self.raw_job(job)['status'],'review')
        self.assertEqual(prefs.list_items(),[])

    def test_paused_retry_cannot_resume_learning(self):
        job=self.add();self.hold(job)
        prefs.set_enabled(False)
        with self.assertRaisesRegex(ValueError,'paused'):queue_review.retry(job)
        self.assertFalse(prefs.enabled())
        self.assertEqual(self.raw_job(job)['status'],'review')

    def test_invalid_retry_identifier_is_rejected(self):
        for value in (None,'','../file','a'*32,True):
            with self.assertRaises(ValueError):queue_review.retry(value)

    def test_validation_does_not_modify_existing_preference_or_manual_flags(self):
        original=prefs.save('回复先给结论。','通用',local_only=True)
        before=prefs.list_items()
        job=self.add();self.hold(job)
        self.assertEqual(prefs.list_items(),before)
        self.assertTrue(prefs.list_items()[0]['local_only'])


if __name__=='__main__':
    unittest.main()
