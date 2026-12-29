"""Synthetic fact API, provenance and migration fixtures. No real user data."""
import base64
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit, parse_qs

sys.path.insert(0,str(Path(__file__).resolve().parent))
import facts, learning, llm, prefs, hook, service

A='a'*64
B='b'*64
C='c'*64


def iso(at):
    return datetime.fromtimestamp(at,timezone.utc).isoformat()


class FactsTests(unittest.TestCase):
    def setUp(self):
        self.home=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(prefs,'DB',self.home/'prefs.sqlite3'))
        self.enterContext(patch.object(learning,'_seal',lambda t:base64.b64encode(t.encode('utf8'))))
        self.enterContext(patch.object(learning,'_unseal',lambda b:base64.b64decode(b).decode('utf8')))
        self.enterContext(patch('socket.socket',side_effect=AssertionError('network disabled')))
        self.enterContext(patch.object(llm,'compare',side_effect=lambda rows,_:[dict(id=r['id'],match='',relation='distinct') for r in rows]))
        self.enterContext(patch.object(facts.project,'key',side_effect=lambda cwd:{'project-a':A,'project-b':B,'project-c':C}[cwd]))
        self.at=time.time()-100
        learning.configure(True)
        facts.activate()
        self.registry=[dict(id='s1',cwd='project-a'),dict(id='s2',cwd='project-b'),dict(id='s3',cwd='project-c')]
        self.banks=[dict(bank_id='codex-demo',name='样例项目')]
        self.rows={'codex-demo':[]}
        self.requests=[]

    def row(self,mid='m1',**changes):
        value=dict(id=mid,text='用户要求今后交付附上复现步骤。',document_id='conversation:s1',
                   metadata={'harness':'codex','source':'chat'},tags=['harness:codex'],fact_type='world',
                   state='valid',updated_at=iso(self.at),occurred_start=iso(self.at-10),mentioned_at=iso(self.at))
        value.update(changes)
        return value

    def fetch(self,url):
        self.requests.append(url)
        parsed=urlsplit(url);q=parse_qs(parsed.query)
        if parsed.path==facts.PREFIX:
            return {'banks':self.banks,'total':len(self.banks)}
        bank=parsed.path.split('/')[-3]
        rows=self.rows.get(bank,[])
        start=facts._time(q['start_date'][0]);end=facts._time(q['end_date'][0])
        values=[r for r in rows if start<=facts._time(r.get('updated_at'))<end]
        values.sort(key=lambda r:r['updated_at'],reverse=True)
        offset=int(q['offset'][0]);limit=int(q['limit'][0])
        return dict(items=values[offset:offset+limit],total=len(values))

    def scan(self,**kwargs):
        return facts.scan_once(fetch=self.fetch,registry=self.registry,**kwargs)

    def job(self):
        with prefs._db() as db:
            return dict(db.execute("SELECT * FROM learning_jobs WHERE source='fact' ORDER BY created DESC LIMIT 1").fetchone())

    def model_row(self,source_id,**changes):
        row=dict(source_id=source_id,topic='delivery_reproduction_steps',scope='通用',
                 text='交付时附上复现步骤。',evidence='用户要求今后交付附上复现步骤。',explicit=True,action='upsert')
        row.update(changes)
        return row

    def test_only_codex_conversation_facts_are_queued(self):
        self.banks += [dict(bank_id='personal-preferences',name='镜像'),dict(bank_id='dsh-demo',name='其他智能体')]
        self.rows['codex-demo']=[self.row(),self.row('assistant',fact_type='observation'),
            self.row('dsh',metadata={'harness':'dsh','source':'chat'}),
            self.row('manual',document_id='correction-test'),self.row('child',document_id='conversation:child'),
            self.row('invalid',state='invalid'),self.row('mirror',tags=['codex-personal-preference'])]
        result=self.scan()
        self.assertEqual((result['banks'],result['queued'],result['errors']),(1,1,0))
        self.assertEqual(self.job()['source'],'fact')
        self.assertFalse(any('personal-preferences/' in url or 'dsh-demo/' in url for url in self.requests))

    def test_repeat_scan_has_no_duplicate_model_jobs(self):
        self.rows['codex-demo']=[self.row()]
        self.assertEqual(self.scan()['queued'],1)
        self.assertEqual(self.scan(force=True)['queued'],0)
        self.assertEqual(sum(learning.status()['counts'].values()),1)

    def test_reference_identifiers_stay_local_instead_of_entering_model_payload(self):
        self.rows['codex-demo']=[self.row(text='REF-ID: conversation:private-id 用户要求今后交付附复现步骤。 | When: 2026-12-29 | Involving: 用户')]
        self.scan()
        text=learning._unseal(self.job()['payload'])
        self.assertNotIn('private-id',text)
        self.assertNotIn('When:',text)
        self.assertIn('复现步骤',text)

    def test_incremental_watermark_is_only_advanced_after_all_pages(self):
        self.rows['codex-demo']=[self.row(str(i)) for i in range(5)]
        with patch.object(facts,'PAGE',2):
            result=self.scan(pages_per_bank=1)
            self.assertEqual(result['queued'],2)
            with prefs._db() as db:
                cursor=dict(db.execute('SELECT * FROM fact_windows').fetchone())
            self.assertEqual((cursor['watermark'],cursor['offset']),(0,2))
            self.scan(pages_per_bank=1)
            self.scan(pages_per_bank=1)
        with prefs._db() as db:
            self.assertEqual(db.execute('SELECT end FROM fact_windows').fetchone()[0],0)
        self.assertEqual(sum(learning.status()['counts'].values()),5)

    def test_modified_fact_cancels_older_job_and_requeues_revision(self):
        self.rows['codex-demo']=[self.row()]
        self.scan();old=self.job()['id']
        self.rows['codex-demo'][0].update(text='用户要求今后附示意图。',updated_at=iso(self.at+1))
        self.scan(force=True)
        self.assertNotEqual(self.job()['id'],old)
        with prefs._db() as db:
            self.assertEqual(tuple(db.execute('SELECT status,reason,payload FROM learning_jobs WHERE id=?',(old,)).fetchone()),
                             ('cancelled','source_invalid',None))

    def test_invalid_and_hard_deleted_fact_retract_their_job(self):
        for mode in ('invalid','deleted'):
            self.rows['codex-demo']=[self.row(mode)]
            self.scan(force=True);jid=self.job()['id']
            if mode=='invalid':self.rows['codex-demo'][0]['state']='invalid'
            else:self.rows['codex-demo']=[]
            self.scan(force=True)
            with prefs._db() as db:
                self.assertEqual(db.execute('SELECT status FROM learning_jobs WHERE id=?',(jid,)).fetchone()[0],'cancelled')

    def test_api_failure_does_not_commit_partial_window_as_complete(self):
        self.rows['codex-demo']=[self.row()]
        def fail(url):
            if '/memories/' in url:raise OSError('synthetic service offline')
            return self.fetch(url)
        result=facts.scan_once(fetch=fail,registry=self.registry)
        self.assertEqual(result['errors'],1)
        with prefs._db() as db:
            self.assertGreater(db.execute('SELECT end FROM fact_windows').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT watermark FROM fact_windows').fetchone()[0],0)
        self.assertEqual(self.scan()['queued'],1)

    def test_source_without_event_time_cannot_directly_activate(self):
        self.rows['codex-demo']=[self.row(occurred_start=None)]
        self.scan()
        self.assertEqual(self.job()['chunked'],1)

    def test_legacy_session_queue_is_replaced_without_changing_active_preferences(self):
        item=prefs.save('默认用中文回答。','通用')
        learning.enqueue('s1','t1',A,'以后交付附步骤。',self.at)
        learning.finish_turn('s1','t1')
        facts.activate()
        self.assertEqual(prefs.list_items()[0]['id'],item)
        with prefs._db() as db:
            self.assertEqual(tuple(db.execute("SELECT status,payload,reason FROM learning_jobs WHERE source='hook'").fetchone()),
                             ('cancelled',None,'replaced_by_facts'))

    def test_only_fact_candidates_trigger_original_resolution(self):
        resolve=Mock(side_effect=AssertionError('unneeded source lookup'))
        self.assertEqual(facts.verify([],[],resolve=resolve),[])
        resolve.assert_not_called()

    def test_unresolved_fact_remains_candidate_even_if_three_projects(self):
        for i,owner in enumerate((A,B,C)):
            self.rows['codex-demo']=[self.row(str(i),document_id='conversation:s'+str(i+1))]
            self.scan(force=True)
            jid=self.job()['id']
            with patch.object(facts,'originals',return_value=[]):
                learning.drain_once(extractor=lambda msgs:[self.model_row(m['id']) for m in msgs])
        item,=prefs.list_items()
        self.assertEqual((item['status'],item['projects']),('candidate',0))
        self.assertEqual(prefs.pending_count(),0)

    def test_on_demand_verification_uses_original_wording_and_conditions(self):
        self.rows['codex-demo']=[self.row()];self.scan();jid=self.job()['id']
        original=dict(id='d'*64,text='以后交付附步骤，除非我明确说省略。',at=self.at-10)
        resolved=self.model_row(original['id'],text='交付附步骤，除非我明确说省略。',evidence=original['text'])
        result=facts.verify([self.model_row(jid)],[],resolve=lambda *_:[original],extractor=lambda _:[resolved])
        self.assertEqual(result[0]['source_id'],jid)
        self.assertTrue(result[0]['verified'])
        self.assertIn('除非',result[0]['text'])

    def test_unverified_retraction_cannot_delete_an_existing_item(self):
        item=prefs.save('默认用中文回答。','通用')
        self.rows['codex-demo']=[self.row()];self.scan();jid=self.job()['id']
        rows=facts.verify([self.model_row(jid,action='retract')],[],resolve=lambda *_:[])
        self.assertEqual((rows[0]['action'],rows[0]['explicit']),('upsert',False))
        self.assertEqual(prefs.list_items()[0]['id'],item)

    def test_summary_candidate_is_discarded_when_source_has_no_preference(self):
        self.rows['codex-demo']=[self.row()];self.scan();jid=self.job()['id']
        original={'id':'d'*64,'text':'这次附上步骤即可。','at':self.at}
        rows=facts.verify([self.model_row(jid)],[],resolve=lambda *_:[original],extractor=lambda _:[])
        self.assertEqual(rows,[])

    def test_fact_job_keeps_payload_encrypted_and_status_has_no_text(self):
        self.rows['codex-demo']=[self.row()];self.scan()
        self.assertNotIn('用户要求今后'.encode('utf8'),prefs.DB.read_bytes())
        self.assertEqual(service.status()['input_source'],'project_facts')
        self.assertNotIn('复现步骤',json.dumps(service.status(),ensure_ascii=False))

    def test_normal_prompt_reads_preferences_without_enqueuing_in_facts_mode(self):
        prefs.save('默认用中文回答。','通用')
        event=dict(hook_event_name='UserPromptSubmit',session_id='s1',turn_id='t1',cwd='project-a',transcript_path='synthetic')
        with patch.object(project:=hook.project,'is_user_thread',return_value=True),patch.object(service,'start'):
            output=hook.handle(dict(event,prompt='帮我解释一下队列。'),prefs)
        self.assertIn('中文',output['hookSpecificOutput']['additionalContext'])
        self.assertEqual(learning.status()['counts'],{})

    def test_correction_uses_control_queue_and_can_be_cancelled(self):
        event=dict(hook_event_name='UserPromptSubmit',session_id='s1',turn_id='t1',cwd='project-a',transcript_path='synthetic')
        with patch.object(hook.project,'is_user_thread',return_value=True),patch.object(service,'start'):
            hook.handle(dict(event,prompt='更正，以后回答详细一些。'),prefs)
            hook.handle(dict(event,prompt='本轮不要记录。'),prefs)
        with prefs._db() as db:
            self.assertEqual(tuple(db.execute('SELECT source,status FROM learning_jobs').fetchone()),('control','cancelled'))

    def test_verified_fact_enters_active_with_source_refs_and_can_be_invalidated(self):
        self.rows['codex-demo']=[self.row()];self.scan()
        def verified(rows,jobs):
            return [dict(r,verified=True,event_time=self.at-10,original_evidence='以后交付附复现步骤。') for r in rows]
        with patch.object(facts,'verify',side_effect=verified):
            self.assertEqual(learning.drain_once(extractor=lambda msgs:[self.model_row(m['id']) for m in msgs]),1)
        item,=prefs.list_items()
        self.assertEqual(item['status'],'active')
        proof,=learning.evidence(item['id'])
        self.assertEqual(proof['memory'],'m1')
        self.assertIn('已核验用户原话',proof['text'])
        self.rows['codex-demo'][0]['state']='invalid'
        self.scan(force=True)
        self.assertEqual(prefs.list_items(),[])
        with prefs._db() as db:
            self.assertEqual(db.execute('SELECT action FROM outbox').fetchone()[0],'remove')

    def test_manual_edit_survives_source_invalidation(self):
        self.rows['codex-demo']=[self.row()];self.scan()
        with patch.object(facts,'verify',side_effect=lambda rows,_:[dict(r,verified=True,event_time=self.at-10) for r in rows]):
            learning.drain_once(extractor=lambda msgs:[self.model_row(m['id']) for m in msgs])
        item=prefs.list_items()[0]
        prefs.save(item['text'],item['scope'],item_id=item['id'])
        self.rows['codex-demo']=[];self.scan(force=True)
        self.assertEqual(prefs.list_items()[0]['id'],item['id'])

    def test_new_fact_revision_cannot_resurrect_a_manual_deletion(self):
        self.rows['codex-demo']=[self.row()];self.scan()
        with patch.object(facts,'verify',side_effect=lambda rows,_:[dict(r,verified=True,event_time=self.at-10) for r in rows]):
            learning.drain_once(extractor=lambda msgs:[self.model_row(m['id']) for m in msgs])
            prefs.remove(prefs.list_items()[0]['id'])
            self.rows['codex-demo'][0]['updated_at']=iso(self.at+1)
            self.scan(force=True)
            learning.drain_once(extractor=lambda msgs:[self.model_row(m['id']) for m in msgs])
        self.assertEqual(prefs.list_items(),[])

    def test_retry_does_not_repeat_successful_fact_extraction(self):
        self.rows['codex-demo']=[self.row()];self.scan()
        model=Mock(side_effect=lambda msgs:[self.model_row(m['id']) for m in msgs])
        verify=Mock(side_effect=llm.ModelError('rate_limited',60))
        with patch.object(facts,'verify',verify):
            self.assertEqual(learning.drain_once(extractor=model),0)
        with prefs._db(True) as db:
            db.execute('UPDATE learning_jobs SET next_attempt=0')
            db.execute("DELETE FROM learning_meta WHERE key='api_not_before'")
        with patch.object(facts,'verify',side_effect=lambda rows,_:[dict(r,verified=False,explicit=False,action='upsert') for r in rows]):
            self.assertEqual(learning.drain_once(extractor=model),1)
        model.assert_called_once()

    def test_support_from_invalid_fact_does_not_count_as_third_project(self):
        self.rows['codex-demo']=[self.row(str(i),document_id='conversation:s'+str(i+1)) for i in range(3)]
        self.scan()
        with patch.object(facts,'verify',side_effect=lambda rows,_:[dict(r,verified=True,explicit=False,event_time=self.at-10) for r in rows]):
            learning.drain_once(extractor=lambda msgs:[self.model_row(m['id']) for m in msgs])
        item,=prefs.list_items();self.assertEqual((item['status'],item['projects']),('active',3))
        self.rows['codex-demo'][0]['state']='invalid';self.scan(force=True)
        item,=prefs.list_items();self.assertEqual((item['status'],item['projects']),('candidate',2))

    def test_privacy_optout_blocks_later_fact_for_same_turn(self):
        facts.control_turn('s1','private',private=True)
        facts.control_turn('s1','private',stop=True)
        self.rows['codex-demo']=[self.row(occurred_start=iso(time.time()-1))]
        self.assertEqual(self.scan()['queued'],0)
        self.assertEqual(learning.status()['counts'],{})

    def test_pause_does_not_advance_fact_cursor(self):
        self.rows['codex-demo']=[self.row()]
        prefs.set_enabled(False)
        self.assertEqual(self.scan()['facts'],0)
        with prefs._db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM fact_windows').fetchone()[0],0)
        prefs.set_enabled(True)
        self.assertEqual(self.scan()['queued'],1)


    def legacy_paused(self):
        self.rows['codex-demo']=[self.row()]
        self.scan()
        jid=self.job()['id']
        with prefs._db(True) as db:
            db.execute("UPDATE learning_jobs SET status='cancelled',reason='paused',payload=NULL WHERE id=?",(jid,))
        return jid

    def test_legacy_paused_job_rehydrated_from_fresh_valid_fact(self):
        jid=self.legacy_paused()
        facts.repair_paused_once()
        self.assertEqual(self.scan()['queued'],1)
        row=self.job()
        self.assertEqual((row['id'],row['status'],row['reason'],row['attempts']),
                         (jid,'ready','recovered_after_pause',0))
        self.assertIn('复现步骤',learning._unseal(row['payload']))
        self.assertEqual(self.scan(force=True)['queued'],0)

    def test_repair_only_resets_scan_once_and_preserves_cooldown(self):
        self.legacy_paused()
        with prefs._db(True) as db:
            db.execute("INSERT INTO learning_meta VALUES ('api_not_before',?)",(str(time.time()+300),))
        facts.repair_paused_once()
        self.scan()
        with prefs._db() as db:
            before=tuple(db.execute('SELECT * FROM fact_windows').fetchone())
        facts.repair_paused_once()
        with prefs._db() as db:
            self.assertEqual(tuple(db.execute('SELECT * FROM fact_windows').fetchone()),before)
            self.assertGreater(float(db.execute("SELECT value FROM learning_meta WHERE key='api_not_before'").fetchone()[0]),time.time())

    def test_repair_does_nothing_until_learning_resumes(self):
        self.legacy_paused()
        learning.configure(False)
        facts.repair_paused_once()
        with prefs._db() as db:
            self.assertIsNone(db.execute("SELECT value FROM learning_meta WHERE key='pause_repair_v1'").fetchone())
        learning.configure(True)
        facts.repair_paused_once()
        self.assertEqual(self.scan()['queued'],1)

    def test_repair_never_revives_other_cancellation_reasons_or_done(self):
        jid=self.legacy_paused()
        for status,reason in [('cancelled','cancelled'),('cancelled','source_invalid'),
                              ('cancelled','replaced_by_facts'),('done','no_match'),('done','active')]:
            with self.subTest(status=status,reason=reason):
                with prefs._db(True) as db:
                    db.execute('UPDATE learning_jobs SET status=?,reason=? WHERE id=?',(status,reason,jid))
                self.assertEqual(self.scan(force=True)['queued'],0)
                self.assertIsNone(self.job()['payload'])

    def test_legacy_paused_source_must_still_be_valid_registered_and_public(self):
        for mode in ('invalid','deleted','unregistered','private'):
            with self.subTest(mode=mode):
                jid=self.legacy_paused()
                if mode=='invalid':self.rows['codex-demo'][0]['state']='invalid'
                elif mode=='deleted':self.rows['codex-demo']=[]
                elif mode=='unregistered':self.registry=[]
                else:
                    with prefs._db(True) as db:
                        db.execute('INSERT OR REPLACE INTO fact_controls VALUES (?,?,?,?,1)',
                                   (prefs._key('s1'),prefs._key('private'),self.at-20,self.at+20))
                self.scan(force=True)
                with prefs._db() as db:
                    row=db.execute('SELECT status,payload FROM learning_jobs WHERE id=?',(jid,)).fetchone()
                    self.assertEqual((row['status'],row['payload']),('cancelled',None))
                self.registry=[dict(id='s1',cwd='project-a')]

    def test_mode_change_cancels_suspended_legacy_queue(self):
        learning.enqueue('s1','t1',A,'以后交付附步骤。',self.at)
        learning.finish_turn('s1','t1')
        learning.configure(False)
        facts.activate()
        learning.configure(True)
        self.assertEqual(learning.status()['counts'],{'cancelled':1})

    def test_pause_during_fetch_does_not_advance_past_unqueued_facts(self):
        self.rows['codex-demo']=[self.row()]
        def pause(url):
            result=self.fetch(url)
            if '/memories/' in url:prefs.set_enabled(False)
            return result
        facts.scan_once(fetch=pause,registry=self.registry)
        with prefs._db() as db:
            self.assertEqual(db.execute('SELECT offset FROM fact_windows').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM learning_jobs').fetchone()[0],0)
        prefs.set_enabled(True)
        self.assertEqual(self.scan()['queued'],1)

    def test_cancelled_inflight_discovery_cannot_recreate_candidate_cache(self):
        self.rows['codex-demo']=[self.row()];self.scan();jid=self.job()['id']
        def invalidate(messages):
            with prefs._db(True) as db:facts.invalidate(db,jid)
            return [self.model_row(m['id']) for m in messages]
        self.assertEqual(learning.drain_once(extractor=invalidate),0)
        with prefs._db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM fact_candidates').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM fact_diagnostics').fetchone()[0],0)
        self.assertEqual(prefs.list_items(),[])

    def test_diagnostics_distinguish_discovery_empty_and_original_rejection(self):
        for mid,stage in [('empty','discovery_empty'),('rejected','verification_rejected')]:
            self.rows['codex-demo']=[self.row(mid)];self.scan(force=True)
            original=dict(id='d'*64,text='这次附步骤即可。',at=self.at)
            with patch.object(facts,'originals',return_value=[original]),patch.object(facts.llm,'extract',return_value=[]):
                learning.drain_once(extractor=(lambda _:[]) if mid=='empty' else
                                    lambda msgs:[self.model_row(m['id']) for m in msgs])
            self.assertEqual(self.job()['reason'],stage)
            self.assertEqual(learning.status()['diagnostics'][-1]['stage'],stage)

    def test_diagnostics_keep_missing_original_reason_after_candidate_is_saved(self):
        self.rows['codex-demo']=[self.row()];self.scan()
        with patch.object(facts,'originals',return_value=[]):
            learning.drain_once(extractor=lambda msgs:[self.model_row(m['id']) for m in msgs])
        diagnostic,=learning.status()['diagnostics']
        self.assertEqual((diagnostic['stage'],diagnostic['outcome']),('origin_missing','candidate'))
        self.assertIn('未找到',prefs.activity.describe(prefs.activity.recent(1)[0]))

    def test_screenshot_workflow_phrases_follow_verified_fact_pipeline(self):
        for index,text in enumerate(('以后先给出方案，再行动','所有项目以后先给出方案，再行动','以后先给我方案，不要直接行动')):
            mid='workflow-'+str(index)
            self.rows['codex-demo']=[self.row(mid,text='用户要求'+text)]
            self.scan(force=True)
            original=dict(id='d'*64,text=text,at=self.at)
            result=self.model_row(original['id'],topic='proposal_before_action',
                                  text='行动前先给出方案。',evidence=text)
            with patch.object(facts,'originals',return_value=[original]),patch.object(facts.llm,'extract',return_value=[result]):
                learning.drain_once(extractor=lambda msgs:[dict(result,source_id=m['id'],evidence=m['text']) for m in msgs])
            item,=prefs.list_items()
            self.assertEqual(item['status'],'active')
            self.assertIn(text,learning.evidence(item['id'])[0]['text'])


class OriginalLookupTests(unittest.TestCase):
    def setUp(self):
        self.home=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path=self.home/'source.jsonl'
        self.enterContext(patch.object(facts.collector,'_path',return_value=self.path))
        self.at=time.time()-60
        self.records=[]
        self.append('session_meta',{'id':'source-session'})
        self.info={'session':'source-session','occurred':self.at,'mentioned':self.at+5}
        self.registry=[dict(id='source-session',rollout_path=str(self.path))]

    def append(self,kind,payload,at=None):
        self.records.append(json.dumps(dict(type=kind,payload=payload,timestamp=iso(at or self.at)),ensure_ascii=False))

    def turn(self,text,*,tid='t1',role='user',complete=True,automatic=False,at=None):
        self.append('event_msg',{'type':'task_started','turn_id':tid,'is_automation':automatic},at)
        self.append('response_item',{'type':'message','role':role,'content':[{'type':'input_text','text':text}]},at)
        self.append('event_msg',{'type':'task_complete' if complete else 'turn_aborted','turn_id':tid},at)

    def lookup(self):
        self.path.write_text('\n'.join(self.records)+'\n',encoding='utf8')
        return facts.originals(self.info,'用户要求今后交付附上复现步骤。',registry=self.registry)

    def test_only_completed_direct_user_messages_are_evidence(self):
        self.turn('以后交付附上复现步骤。')
        self.turn('以后交付附上复现步骤。',tid='assistant',role='assistant')
        self.turn('以后交付附上复现步骤。',tid='abort',complete=False)
        self.turn('以后交付附上复现步骤。',tid='machine',automatic=True)
        self.turn('【历史对话归档】以后交付附上复现步骤。',tid='archive')
        rows=self.lookup();self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['text'],'以后交付附上复现步骤。')

    def test_private_turn_and_future_message_are_excluded(self):
        self.turn('以后交付附上复现步骤。本轮不要记录。')
        self.turn('以后交付附上复现步骤。',tid='future',at=self.at+3600)
        self.assertEqual(self.lookup(),[])

    def test_other_session_cannot_substitute_as_source(self):
        self.records=[];self.append('session_meta',{'id':'other'})
        self.turn('以后交付附上复现步骤。')
        self.assertEqual(self.lookup(),[])

    def test_fact_summary_may_contain_extra_progress_without_hiding_short_user_evidence(self):
        self.turn('以后先给我方案，不要直接行动',at=self.at+190)
        self.path.write_text('\n'.join(self.records)+'\n',encoding='utf8')
        evidence='用户要求以后先给方案，等用户明确同意后再实施，且刚才只做只读核查，没有修改代码配置或启动提取任务。'
        self.assertEqual(len(facts.originals(self.info,evidence,registry=self.registry)),1)

    def test_relative_control_reference_loads_only_prior_user_context(self):
        self.turn('以后交付附复现步骤。',at=self.at-5)
        self.path.write_text('\n'.join(self.records)+'\n',encoding='utf8')
        job=dict(payload=base64.b64encode('撤回刚才那条偏好。'.encode('utf8')),session=prefs._key('source-session'),occurred=self.at+1)
        with patch.object(learning,'_unseal',lambda b:base64.b64decode(b).decode('utf8')):
            with patch.object(collector:=facts.collector,'_registry',return_value=self.registry):
                rows=facts.control_context(job)
        self.assertEqual(len(rows),1)
        self.assertIn('复现步骤',rows[0]['text'])


if __name__=='__main__':unittest.main()
