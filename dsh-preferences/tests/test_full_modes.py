"""Full and incremental requests use isolated stores and synthetic fact pages."""
import base64
from datetime import datetime,timezone
import importlib
import json
import os
from pathlib import Path
import sys
import tempfile
from types import ModuleType
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs,urlsplit,unquote

if os.environ.get('PREFERENCE_TEST_BACKEND'):
    folder=Path(os.environ['PREFERENCE_TEST_BACKEND']).resolve(strict=True)
    package=ModuleType('_test_full_backend')
    package.__path__=[str(folder)]
    sys.modules[package.__name__]=package
    prefs,learning,facts,manual,service=[importlib.import_module(package.__name__+'.'+name)
                                      for name in ('prefs','learning','facts','manual','service')]
    OWNER='codex'
else:
    from dsh_prefs import prefs,learning,facts,manual,service
    OWNER='dsh'


class FullModeTests(unittest.TestCase):
    def setUp(self):
        self.folder=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(prefs,'DB',self.folder/'prefs.sqlite3'))
        self.enterContext(patch.object(learning,'_seal',lambda t:base64.b64encode(t.encode())))
        self.enterContext(patch.object(learning,'_unseal',lambda b:base64.b64decode(b).decode()))
        self.enterContext(patch.object(service,'start',return_value=True))
        self.enterContext(patch('socket.socket',side_effect=AssertionError('network disabled')))
        self.owner='a'*64
        self.enterContext(patch.object(facts.project,'key',return_value=self.owner))
        if hasattr(facts,'workspace'):
            self.enterContext(patch.object(facts.workspace,'digest_bank',return_value=self.owner))
        learning.configure(True)
        facts.activate()
        self.at=time.time()-10000
        self.bid=OWNER+'-synthetic'
        self.rows=[]
        self.registry=[dict(id='synthetic-session',cwd='synthetic-project')]

    def row(self,mid):
        iso=datetime.fromtimestamp(self.at,timezone.utc).isoformat()
        return dict(id=mid,text='用户要求以后交付附复现步骤。',document_id='conversation:synthetic-session',
            metadata=dict(harness=OWNER,source='chat'),tags=['harness:'+OWNER],fact_type='world',
            state='valid',updated_at=iso,occurred_start=iso,mentioned_at=iso)

    def fetch(self,url):
        path=urlsplit(url)
        if path.path==facts.PREFIX:
            return dict(banks=[dict(bank_id=self.bid,name='合成项目')],total=1)
        q=parse_qs(path.query)
        start=facts._time(q['start_date'][0]);end=facts._time(q['end_date'][0])
        rows=[r for r in self.rows if start<=facts._time(r['updated_at'])<end]
        offset=int(q['offset'][0]);limit=int(q['limit'][0])
        return dict(items=rows[offset:offset+limit],total=len(rows))

    def scan(self,**kwargs):
        return facts.scan_once(fetch=self.fetch,registry=self.registry,**kwargs)

    def jobs(self):
        with prefs._db() as db:
            return [dict(r) for r in db.execute('SELECT * FROM learning_jobs')]

    def test_full_recovers_historical_fact_previously_filtered_by_baseline(self):
        self.rows=[self.row('old')]
        with prefs._db(True) as db:
            db.execute("INSERT OR REPLACE INTO learning_meta VALUES ('first_active_at',?)",(str(time.time()),))
        if OWNER=='dsh':
            self.scan(force=True)
        else:
            facts.scan_once(fetch=self.fetch,registry=[],force=True)
        self.assertEqual(self.jobs(),[])
        self.assertEqual(self.scan(historical=True)['queued'],1)
        self.assertEqual(len(self.jobs()),1)

    def test_full_reuses_successfully_processed_revision(self):
        self.rows=[self.row('old')]
        self.scan(force=True)
        with prefs._db(True) as db:
            db.execute("UPDATE learning_jobs SET status='done',payload=NULL")
        self.assertEqual(self.scan(historical=True)['queued'],0)
        self.assertEqual(self.jobs()[0]['status'],'done')

    def test_full_does_not_reset_incremental_cursor(self):
        self.rows=[self.row('old')]
        self.scan(force=True)
        with prefs._db() as db:before=[tuple(r) for r in db.execute('SELECT * FROM fact_windows')]
        self.scan(historical=True)
        with prefs._db() as db:after=[tuple(r) for r in db.execute('SELECT * FROM fact_windows')]
        self.assertEqual(before,after)

    def test_full_pages_resume_and_finished_banks_are_not_restarted(self):
        self.rows=[self.row(str(i)) for i in range(5)]
        with patch.object(facts,'PAGE',2):
            self.assertEqual(self.scan(historical=True,pages_per_bank=1)['facts'],2)
            self.assertEqual(self.scan(historical=True,pages_per_bank=1)['facts'],2)
            self.assertEqual(self.scan(historical=True,pages_per_bank=1)['facts'],1)
            self.assertEqual(self.scan(historical=True,pages_per_bank=1)['facts'],0)

    def test_full_request_only_enqueues_and_never_runs_scan_or_model(self):
        with patch.object(facts,'scan_once',side_effect=AssertionError('scan in request')), \
             patch.object(learning,'drain_once',side_effect=AssertionError('model in request')):
            result=manual.request('full')
        self.assertEqual((result['mode'],result['state']),('full','checking'))

    def test_modes_cannot_replace_each_other_while_request_is_running(self):
        first=manual.request('incremental')
        with self.assertRaisesRegex(ValueError,'extraction_busy'):manual.request('full')
        self.assertEqual(manual.status()['requestedAt'],first['requestedAt'])

    def test_repeated_full_requests_preserve_token_and_progress(self):
        first=manual.request('full')
        with prefs._db(True) as db:db.execute('UPDATE manual_options SET scanned=12')
        again=manual.request('full')
        self.assertEqual(again['requestedAt'],first['requestedAt'])
        self.assertEqual(again['scanned'],12)

    def test_full_completion_changes_default_to_incremental(self):
        manual.request('full')
        with patch.object(facts,'scan_once',return_value=dict(errors=0,facts=7,queued=0,banks=1)) as scan:
            manual.tick()
        scan.assert_called_once_with(poll=True,historical=True)
        manual.finish()
        result=manual.status()
        self.assertEqual((result['state'],result['scanned'],result['defaultMode']),('completed',7,'incremental'))
        self.assertGreater(result['finishedAt'],0)

    def test_incremental_completion_does_not_claim_historical_completion(self):
        manual.request('incremental')
        with patch.object(facts,'scan_once',return_value=dict(errors=0,facts=0,queued=0,banks=0)):
            manual.tick()
        manual.finish()
        self.assertEqual(manual.status()['defaultMode'],'full')

    def test_failed_full_scan_retries_same_mode_and_request(self):
        first=manual.request('full')
        with patch.object(facts,'scan_once',return_value=dict(errors=1,facts=2,queued=0,banks=1)):
            manual.tick()
        again=manual.request('full')
        self.assertEqual(again['requestedAt'],first['requestedAt'])
        self.assertEqual(again['mode'],'full')

    def test_full_preserves_existing_cooldown(self):
        until=time.time()+1000
        with prefs._db(True) as db:db.execute("INSERT OR REPLACE INTO learning_meta VALUES ('api_not_before',?)",(str(until),))
        manual.request('full')
        with prefs._db() as db:self.assertEqual(float(db.execute("SELECT value FROM learning_meta WHERE key='api_not_before'").fetchone()[0]),until)

    def test_invalid_mode_never_creates_request(self):
        for value in ('all','',None,True,[],{}):
            with self.assertRaises(ValueError):manual.request(value)

    def test_full_does_not_bypass_owner_or_privacy_checks(self):
        bad=self.row('foreign');bad['metadata']['harness']='other'
        self.rows=[bad]
        self.assertEqual(self.scan(historical=True)['queued'],0)

    def test_paused_full_preserves_cursor_and_does_not_run(self):
        manual.request('full')
        prefs.set_enabled(False)
        self.assertEqual(self.scan(historical=True)['facts'],0)
        with self.assertRaisesRegex(ValueError,'paused'):manual.request('full')

    def test_failed_full_does_not_reset_completed_bank_cursor(self):
        manual.request('full')
        self.rows=[self.row('old')]
        self.scan(historical=True)
        with prefs._db(True) as db:
            before=[tuple(r) for r in db.execute('SELECT * FROM fact_full_windows')]
            db.execute("UPDATE manual_extraction SET error='scan_failed'")
        manual.request('full')
        with prefs._db() as db:after=[tuple(r) for r in db.execute('SELECT * FROM fact_full_windows')]
        self.assertEqual(before,after)

    def test_full_does_not_revive_cancelled_private_job(self):
        self.rows=[self.row('old')]
        self.scan(force=True)
        with prefs._db(True) as db:
            db.execute("UPDATE learning_jobs SET status='cancelled',reason='cancelled',payload=NULL")
        self.scan(historical=True)
        self.assertEqual(self.jobs()[0]['status'],'cancelled')

    def test_stale_completion_cannot_finish_a_new_request(self):
        manual.request('incremental')
        with patch.object(facts,'scan_once',return_value=dict(errors=0,facts=0,banks=0,queued=0)):
            manual.tick()
        old=manual.status()
        manual.request('full')
        with patch.object(manual,'status',return_value=old):manual.finish()
        self.assertEqual(manual.status()['state'],'checking')


if __name__=='__main__':
    unittest.main()
