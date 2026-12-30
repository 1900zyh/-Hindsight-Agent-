"""Manual requests exercise the existing queue without credentials or networks."""
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch,Mock
from concurrent.futures import ProcessPoolExecutor
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent))
import facts,learning,manual,prefs,service
import llm


def concurrent_request(path):
    prefs.DB=Path(path)
    with patch.object(service,'start',return_value=True):
        return manual.request()['requestedAt']


class ManualExtractionTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(prefs,'DB',self.root/'preferences.sqlite3'))
        self.enterContext(patch.object(learning,'_seal',lambda value:value[::-1].encode('utf8')))
        self.enterContext(patch.object(learning,'_unseal',lambda value:bytes(value).decode('utf8')[::-1]))
        self.enterContext(patch('socket.socket',side_effect=AssertionError('network disabled')))
        self.enterContext(patch.object(llm,'compare',side_effect=lambda rows,_:[dict(id=r['id'],match='',relation='distinct') for r in rows]))
        self.wake=self.enterContext(patch.object(service,'start',return_value=True))
        learning.configure(True);facts.activate()

    def add(self):
        return learning.enqueue('session','turn','a'*64,'更正，以后回答详细些。',time.time()-1,source='control')

    def ready(self):
        jid=self.add();learning.finish_turn('session','turn');return jid

    def scan(self,result=None,partial=False):
        def scan(**kwargs):
            with prefs._db(True) as db:
                facts.ensure(db)
                if partial:
                    db.execute("INSERT OR REPLACE INTO fact_windows VALUES ('codex-demo',0,0,1,0,1,0,0)")
                else:db.execute('UPDATE fact_windows SET end=0')
            return result or dict(banks=1,facts=1,queued=0,errors=0)
        with patch.object(facts,'scan_once',side_effect=scan) as scanner:
            manual.tick()
        return scanner

    def test_request_is_fast_and_never_calls_model_or_scans(self):
        with patch.object(facts,'scan_once',side_effect=AssertionError('scan in HTTP worker')):
            with patch.object(learning,'drain_once',side_effect=AssertionError('model in HTTP worker')):
                result=manual.request()
        self.assertEqual(result['state'],'checking')
        self.wake.assert_called_once()

    def test_exhausted_task_shows_review_without_claiming_completion(self):
        import queue_review
        jid=self.ready();manual.request();self.scan()
        with prefs._db(True) as db:
            db.execute("UPDATE learning_jobs SET status='retry' WHERE id=?",(jid,))
            for _ in range(3):queue_review.failed(db,jid,'invalid_evidence','evidence_not_exact')
        result=manual.status()
        self.assertEqual((result['state'],result['pending'],result['processed'],result['reviewCount']),('review',0,0,1))
        manual.finish()
        with prefs._db() as db:self.assertFalse(db.execute('SELECT finished FROM manual_extraction').fetchone()[0])

    def test_repeated_clicks_share_request_and_baseline(self):
        manual.request()
        with prefs._db() as db:
            token=db.execute('SELECT token FROM manual_extraction').fetchone()[0]
        for _ in range(5):manual.request()
        with prefs._db() as db:
            self.assertEqual(db.execute('SELECT token FROM manual_extraction').fetchone()[0],token)
            self.assertEqual(db.execute('SELECT count(*) FROM manual_extraction').fetchone()[0],1)

    def test_concurrent_http_workers_share_a_single_request(self):
        with ProcessPoolExecutor(max_workers=4) as executor:
            requests=list(executor.map(concurrent_request,[str(prefs.DB)]*18))
        self.assertEqual(len(set(requests)),1)
        with prefs._db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM manual_extraction').fetchone()[0],1)

    def test_scan_bypasses_poll_delay_without_forcing_full_reprocessing(self):
        manual.request()
        scanner=self.scan()
        scanner.assert_called_once_with(poll=True)
        self.assertEqual(manual.status()['state'],'completed')

    def test_partial_scan_continues_and_button_remains_checking(self):
        manual.request();self.scan(partial=True)
        self.assertEqual(manual.status()['state'],'checking')
        scanner=self.scan()
        scanner.assert_called_once_with(poll=False)
        self.assertEqual(manual.status()['state'],'completed')

    def test_existing_cooldown_is_preserved_and_visible(self):
        jid=self.ready()
        with prefs._db(True) as db:
            db.execute("INSERT OR REPLACE INTO learning_meta VALUES ('api_not_before',?)",(str(time.time()+120),))
        manual.request();self.scan()
        result=manual.status()
        self.assertEqual((result['state'],result['pending'],result['total']),('waiting',1,1))
        self.assertGreater(result['retryAt'],time.time()*1000+100000)
        with prefs._db() as db:
            self.assertGreater(float(db.execute("SELECT value FROM learning_meta WHERE key='api_not_before'").fetchone()[0]),time.time()+100)

    def test_only_future_retry_shows_its_reason_and_deadline(self):
        jid=self.ready();manual.request();self.scan()
        with prefs._db(True) as db:
            db.execute("UPDATE learning_jobs SET status='retry',reason='timeout',next_attempt=? WHERE id=?",(time.time()+90,jid))
        result=manual.status()
        self.assertEqual((result['state'],result['retryReason']),('waiting','timeout'))
        self.assertGreater(result['retryAt'],time.time()*1000+80000)

    def test_other_ready_work_keeps_extracting_after_one_timeout(self):
        jid=self.ready();manual.request();self.scan()
        other=learning.enqueue('other','other','a'*64,'以后给出复现步骤。',time.time(),source='control')
        learning.finish_turn('other','other')
        with prefs._db(True) as db:
            db.execute('INSERT INTO manual_jobs VALUES (?)',(other,))
            db.execute("UPDATE learning_jobs SET status='retry',reason='timeout',next_attempt=? WHERE id=?",(time.time()+90,jid))
        result=manual.status()
        self.assertEqual((result['state'],result['retryReason'],result['retryAt']),('extracting','',0))

    def test_running_request_and_processed_counts(self):
        jid=self.ready();manual.request();self.scan()
        self.assertEqual(manual.status()['state'],'extracting')
        with prefs._db(True) as db:
            db.execute("UPDATE learning_jobs SET status='done',payload=NULL WHERE id=?",(jid,))
        self.assertEqual((manual.status()['state'],manual.status()['processed']),('completed',1))

    def test_new_candidate_and_activated_counts_use_request_baseline(self):
        old=prefs.save('默认用中文回答。','通用')
        jid=self.ready()
        manual.request();self.scan()
        learning.drain_once(extractor=lambda messages:[dict(source_id=m['id'],topic='response_length',scope='技术问题',
            text='回答时详细解释。',evidence=m['text'],explicit=True,action='upsert') for m in messages])
        state=manual.status()
        self.assertEqual((state['newActive'],state['newCandidates']),(1,0))
        manual.finish()
        prefs.save('优先给出总结。','报告')
        self.assertEqual(manual.status()['newActive'],1)

    def test_unrelated_manual_edit_is_not_counted_as_an_extraction_result(self):
        manual.request();self.scan()
        prefs.save('回答详细解释。','技术问题')
        self.assertEqual(manual.status()['newActive'],0)

    def test_completed_request_can_be_started_again_without_replaying_jobs(self):
        manual.request();self.scan();manual.finish()
        with prefs._db() as db:before=db.execute('SELECT token FROM manual_extraction').fetchone()[0]
        manual.request()
        with prefs._db() as db:after=db.execute('SELECT token FROM manual_extraction').fetchone()[0]
        self.assertNotEqual(before,after)
        self.assertEqual(manual.status()['state'],'checking')

    def test_paused_learning_is_not_silently_reenabled(self):
        prefs.set_enabled(False)
        with self.assertRaisesRegex(ValueError,'extraction_paused'):manual.request()
        self.assertFalse(prefs.enabled())
        self.wake.assert_not_called()

    def test_pause_retains_manual_pending_count_and_request_identity(self):
        self.ready();manual.request();self.scan()
        before=manual.status()
        prefs.set_enabled(False)
        paused=manual.status()
        self.assertEqual((paused['state'],paused['pending'],paused['processed']),('paused',1,0))
        prefs.set_enabled(True)
        resumed=manual.request()
        self.assertEqual((resumed['requestedAt'],resumed['pending']),(before['requestedAt'],1))

    def test_failure_is_visible_and_retryable(self):
        manual.request();self.scan(result=dict(banks=0,facts=0,queued=0,errors=1))
        self.assertEqual((manual.status()['state'],manual.status()['error']),('error','scan_failed'))
        manual.request();self.scan()
        self.assertEqual(manual.status()['state'],'completed')

    def test_pause_overrides_a_completed_snapshot(self):
        manual.request();self.scan();manual.finish()
        prefs.set_enabled(False)
        self.assertEqual(manual.status()['state'],'paused')
        prefs.set_enabled(True)
        self.assertEqual(manual.status()['state'],'completed')

    def test_failed_worker_launch_is_visible(self):
        self.wake.return_value=False
        result=manual.request()
        self.assertEqual((result['state'],result['error']),('error','worker_unavailable'))

    def test_dead_worker_is_recoverable_by_clicking_again(self):
        manual.request()
        with prefs._db(True) as db:db.execute('UPDATE manual_extraction SET requested=requested-120')
        with patch.object(service,'_worker_locked',return_value=False):
            result=manual.status()
        self.assertEqual((result['state'],result['error']),('error','worker_unavailable'))
        before=self.wake.call_count
        manual.request()
        self.assertEqual(self.wake.call_count,before+1)

    def test_public_status_does_not_reveal_sources_paths_or_texts(self):
        import json
        self.ready();manual.request();self.scan()
        public=json.dumps(manual.status(),ensure_ascii=False)
        for value in ('session','更正',str(self.root),'a'*64):self.assertNotIn(value,public)


if __name__=='__main__':unittest.main()
