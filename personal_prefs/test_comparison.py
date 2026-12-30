"""Semantic comparison contracts and isolated preference lifecycle regression tests."""
import base64
from datetime import datetime,timezone
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock,patch

sys.path.insert(0,str(Path(__file__).resolve().parent))
import comparison,facts,learning,llm,prefs


OLD='跨项目个人偏好仅在 Codex 项目之间共享，与其他智能体隔离，入口放在 Codex 分类内。'
NEW='个人偏好只在 Codex 自己的项目间共享，其他智能体不能读写。'


def decision(proposals,existing,relation='covered'):
    return [dict(id=p['id'],match=existing[0]['id'] if relation!='distinct' else '',relation=relation) for p in proposals]


class ComparisonContractTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('socket.socket',side_effect=AssertionError('network disabled')))
        self.proposals=[dict(id='proposal-0',text=NEW,scope='通用')]
        self.existing=[dict(id='a'*32,text=OLD,scope='通用')]

    def call(self,decisions,*,proposals=None,existing=None,finish='stop',extra=None):
        data=dict(decisions=decisions)
        if extra:data.update(extra)
        self.transport=Mock(return_value={'choices':[dict(finish_reason=finish,message=dict(content=json.dumps(data))) ]})
        return llm.compare(proposals or self.proposals,self.existing if existing is None else existing,transport=self.transport)

    def test_prompt_separates_comparison_from_evidence_and_extracting(self):
        result=self.call(decision(self.proposals,self.existing))
        self.assertEqual(result[0]['relation'],'covered')
        payload=self.transport.call_args.args[0]
        self.assertIn('existing 仅供比对，不能作为用户原话',payload['messages'][0]['content'])
        self.assertIn('不生成或改写偏好正文',payload['messages'][0]['content'])
        self.assertEqual(set(json.loads(payload['messages'][1]['content'])),{'existing'})
        self.assertEqual(set(json.loads(payload['messages'][2]['content'])),{'proposals'})
        self.assertEqual(payload['model'],'glm-4.7-flash')

    def test_all_relations_are_validated(self):
        for relation in ('distinct','duplicate','covered','supplement','conflict'):
            self.assertEqual(self.call(decision(self.proposals,self.existing,relation))[0]['relation'],relation)

    def test_fabricated_ids_wrong_scope_and_unsafe_outputs_are_rejected(self):
        cases=[dict(id='proposal-0',match='made-up',relation='duplicate'),
               dict(id='proposal-0',match='a'*32,relation='erase'),
               dict(id='proposal-0',match='a'*32,relation='distinct'),
               dict(id='proposal-0',match='',relation='duplicate'),
               dict(id='unknown',match='',relation='distinct'),
               dict(id='proposal-0',match='a'*32,relation='covered',text='model rewritten value')]
        for row in cases:
            with self.subTest(row=row),self.assertRaises(llm.ModelError):self.call([row])
        with self.assertRaises(llm.ModelError):
            self.call(decision(self.proposals,self.existing),existing=[dict(self.existing[0],scope='论文')])

    def test_empty_duplicate_extra_and_truncated_replies_are_rejected(self):
        for rows in ([],decision(self.proposals,self.existing)*2):
            with self.assertRaises(llm.ModelError):self.call(rows)
        with self.assertRaises(llm.ModelError):self.call(decision(self.proposals,self.existing),extra={'preferences':[]})
        with self.assertRaises(llm.ModelError):self.call(decision(self.proposals,self.existing),finish='length')

    def test_proposals_can_only_match_earlier_proposals(self):
        proposals=self.proposals+[dict(id='proposal-1',text=NEW,scope='通用')]
        rows=[dict(id='proposal-0',match='',relation='distinct'),dict(id='proposal-1',match='proposal-0',relation='duplicate')]
        self.assertEqual(len(self.call(rows,proposals=proposals,existing=[])),2)
        for rows in ([dict(id='proposal-0',match='proposal-1',relation='duplicate'),dict(id='proposal-1',match='',relation='distinct')],
                     [dict(id='proposal-0',match='proposal-0',relation='duplicate')]):
            with self.assertRaises(llm.ModelError):self.call(rows,proposals=proposals if len(rows)==2 else self.proposals,existing=[])


class ComparisonLifecycleTests(unittest.TestCase):
    def setUp(self):
        folder=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(prefs,'DB',folder/'preferences.sqlite3'))
        self.enterContext(patch.object(learning,'_seal',lambda t:base64.b64encode(t.encode('utf8'))))
        self.enterContext(patch.object(learning,'_unseal',lambda b:base64.b64decode(b).decode('utf8')))
        self.enterContext(patch('socket.socket',side_effect=AssertionError('network disabled')))
        learning.configure(True)
        self.at=time.time()-10

    def old(self,text=OLD,**kwargs):
        return prefs.save(text,'通用',**kwargs)

    def add(self,text=NEW,*,turn='turn',owner='a'*64):
        jid=learning.enqueue('main',turn,owner,'以后所有项目'+text,self.at)
        learning.finish_turn('main',turn)
        return jid

    def rows(self,messages,*,text=NEW,explicit=True,action='upsert'):
        return [dict(source_id=m['id'],topic='personal_preference_sharing_scope',scope='通用',text=text,
                     evidence=m['text'],explicit=explicit,action=action) for m in messages]

    def process(self,relation='covered',**kwargs):
        return learning.drain_once(extractor=lambda msgs:self.rows(msgs,**kwargs),
                                   comparer=lambda proposals,existing:decision(proposals,existing,relation))

    def raw(self,item_id):
        with prefs._db() as db:return dict(db.execute('SELECT * FROM items WHERE id=?',(item_id,)).fetchone() or {})

    def candidate(self,text=NEW,topic='another_sharing_scope',reason='项目事实待核验，候选仅供审核'):
        item_id=prefs._key(text,topic)[:32]
        with prefs._db(True) as db:
            db.execute("INSERT INTO items VALUES (?,?,?,?,?,'candidate',0,81,?,?)",
                       (item_id,topic,'通用','novel',text,reason,prefs._now()))
        return item_id

    def test_screenshot_covered_candidate_does_not_duplicate_manual_active(self):
        old=self.old();before=self.raw(old);self.add()
        self.assertEqual(self.process(),1)
        self.assertEqual(self.raw(old),before)
        self.assertEqual(len(prefs.list_items()),1)
        with prefs._db() as db:
            self.assertEqual(db.execute('SELECT reason FROM learning_jobs').fetchone()[0],'duplicate')
            self.assertEqual(db.execute('SELECT count(*) FROM comparison_links').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM evidence').fetchone()[0],0)

    def test_exact_local_duplicate_needs_no_model(self):
        self.old(NEW);self.add()
        model=Mock(side_effect=AssertionError('unnecessary request'))
        self.assertEqual(learning.drain_once(extractor=self.rows,comparer=model),1)
        model.assert_not_called()
        self.assertEqual(len(prefs.list_items()),1)

    def test_supplement_and_conflict_keep_manual_active_unchanged_and_candidate(self):
        for relation in ('supplement','conflict'):
            with self.subTest(relation=relation):
                if prefs.list_items():
                    for item in prefs.list_items():prefs.remove(item['id'])
                old=self.old();before=self.raw(old)
                self.add(turn=relation,text=NEW+relation)
                self.process(relation,text=NEW+relation)
                self.assertEqual(self.raw(old),before)
                candidates=[i for i in prefs.list_items() if i['status']=='candidate']
                self.assertEqual(len(candidates),1)
                self.assertEqual(candidates[0]['reason'],comparison.REASONS[relation])
                self.assertEqual(candidates[0]['projects'],0)

    def test_review_cannot_autoactivate_on_a_later_exact_repeat(self):
        self.old();self.add();self.process('conflict')
        self.add(turn='repeat',owner='b'*64)
        self.process('duplicate')
        candidates=[i for i in prefs.list_items() if i['status']=='candidate']
        self.assertEqual(len(candidates),1)
        self.assertEqual(candidates[0]['projects'],0)

    def test_unrelated_preference_remains_independent(self):
        self.old();self.add();self.process('distinct')
        self.assertEqual(len([i for i in prefs.list_items() if i['status']=='active']),2)

    def test_equivalent_candidate_uses_its_own_verified_project_evidence(self):
        item=self.candidate(text=NEW)
        for index,owner in enumerate(('a'*64,'b'*64,'c'*64)):
            self.add(turn='project-'+str(index),owner=owner)
            self.process('duplicate',explicit=False)
        current=self.raw(item)
        self.assertEqual(current['status'],'active')
        self.assertEqual(next(i for i in prefs.list_items() if i['id']==item)['projects'],3)

    def test_existing_richer_candidate_does_not_gain_votes_from_subset(self):
        item=self.candidate(text=OLD)
        self.add();self.process('covered')
        self.assertEqual(self.raw(item)['status'],'candidate')
        self.assertEqual(prefs.list_items()[0]['projects'],0)

    def test_condition_and_negation_changes_remain_visible_for_review(self):
        old=self.old('所有项目默认只做电脑端，除非明确要求手机端。')
        text='所有项目只做电脑端，不接受手机端要求。'
        self.add(text=text);self.process('conflict',text=text)
        self.assertEqual(self.raw(old)['text'],'所有项目默认只做电脑端，除非明确要求手机端。')
        item=next(i for i in prefs.list_items() if i['status']=='candidate')
        self.assertEqual(item['text'],text)

    def test_source_deletion_during_comparison_prevents_old_result(self):
        old=self.old();self.add()
        def compare(proposals,existing):
            prefs.remove(old)
            return decision(proposals,existing,'covered')
        self.assertEqual(learning.drain_once(extractor=self.rows,comparer=compare),0)
        self.assertEqual(prefs.list_items(),[])

    def test_targeted_historical_sweep_leaves_unselected_candidate_untouched(self):
        self.old();first=self.candidate(topic='first');second=self.candidate(NEW+'第二条。',topic='second')
        before=self.raw(second)
        self.assertEqual(comparison.sweep_once(item_id=first,comparer=lambda p,e:decision(p,e)),1)
        self.assertEqual(self.raw(second),before)

    def test_same_batch_cross_topic_equivalence_is_deduplicated(self):
        self.add()
        def extract(messages):
            first=self.rows(messages)[0]
            return [first,dict(first,text='偏好只在 Codex 项目之间共享。',topic='memory_sharing_scope')]
        def compare(proposals,existing):
            return [dict(id=proposals[0]['id'],match='',relation='distinct'),
                    dict(id=proposals[1]['id'],match=proposals[0]['id'],relation='covered')]
        self.assertEqual(learning.drain_once(extractor=extract,comparer=compare),1)
        self.assertEqual(len(prefs.list_items()),1)

    def test_cross_scope_values_are_not_compared(self):
        prefs.save(OLD,'论文');self.add()
        model=Mock(side_effect=AssertionError('wrong scope'))
        learning.drain_once(extractor=self.rows,comparer=model)
        model.assert_not_called()
        self.assertEqual(len(prefs.list_items()),2)

    def test_local_only_and_sensitive_manual_literals_are_not_sent(self):
        self.old(local_only=True)
        prefs.save('示例联系邮箱 person@example.test','通用')
        self.add()
        model=Mock(side_effect=AssertionError('private comparator data'))
        learning.drain_once(extractor=self.rows,comparer=model)
        model.assert_not_called()

    def test_comparison_payload_has_no_source_messages_evidence_or_projects(self):
        self.old();self.add()
        calls=[]
        def compare(proposals,existing):
            calls.append((proposals,existing))
            return decision(proposals,existing)
        learning.drain_once(extractor=self.rows,comparer=compare)
        for group in calls[0]:
            for item in group:self.assertEqual(set(item),{'id','text','scope'})
        self.assertNotIn('source_id',json.dumps(calls))

    def test_model_failure_keeps_job_encrypted_and_retryable(self):
        self.old();jid=self.add()
        learning.drain_once(extractor=self.rows,comparer=Mock(side_effect=llm.ModelError('rate_limited',120)))
        with prefs._db() as db:
            job=db.execute('SELECT * FROM learning_jobs WHERE id=?',(jid,)).fetchone()
            self.assertEqual((job['status'],job['reason']),('retry','rate_limited'))
            self.assertIsNotNone(job['payload'])
            self.assertGreater(job['next_attempt'],time.time()+100)
        self.assertEqual(len(prefs.list_items()),1)

    def test_manual_edit_during_comparison_discards_stale_result(self):
        old=self.old();self.add()
        def compare(proposals,existing):
            prefs.save(OLD+'保留额外条件。','通用',item_id=old)
            return decision(proposals,existing)
        self.assertEqual(learning.drain_once(extractor=self.rows,comparer=compare),0)
        self.assertEqual(len(prefs.list_items()),1)
        self.assertIn('额外条件',self.raw(old)['text'])
        self.assertEqual(learning.status()['counts'],{'retry':1})

    def test_pause_or_cancel_during_comparison_cannot_apply_result(self):
        self.old();self.add()
        def compare(proposals,existing):
            prefs.set_enabled(False)
            learning.finish_turn('main','turn',completed=False)
            prefs.set_enabled(True)
            return decision(proposals,existing,'conflict')
        self.assertEqual(learning.drain_once(extractor=self.rows,comparer=compare),0)
        self.assertEqual(len(prefs.list_items()),1)
        self.assertEqual(learning.status()['counts'],{'cancelled':1})

    def test_all_existing_pages_are_checked(self):
        for i in range(26):self.old('固定偏好第'+str(i)+'项。')
        self.add()
        calls=[]
        def compare(proposals,existing):
            calls.append(len(existing))
            return decision(proposals,existing,'distinct' if len(existing)==24 else 'covered')
        learning.drain_once(extractor=self.rows,comparer=compare)
        self.assertEqual(calls,[24,2])
        self.assertEqual(len(prefs.list_items()),26)

    def test_deleted_candidate_is_not_recreated_by_comparison(self):
        item=self.old(NEW);prefs.remove(item);self.add()
        self.process('distinct')
        self.assertEqual(prefs.list_items(),[])

    def test_historical_duplicate_archives_encrypted_candidate_and_preserves_manual(self):
        old=self.old();before=self.raw(old);item=self.candidate()
        self.assertEqual(comparison.sweep_once(comparer=lambda p,e:decision(p,e)),1)
        self.assertEqual(self.raw(old),before)
        self.assertEqual(self.raw(item),{})
        with prefs._db() as db:
            row=db.execute('SELECT * FROM comparison_archives WHERE id=?',(item,)).fetchone()
            self.assertEqual(json.loads(learning._unseal(row['payload']))['item']['text'],NEW)
            self.assertEqual(row['target'],old)
            self.assertFalse(NEW.encode('utf8') in bytes(row['payload']))

    def test_historical_supplement_keeps_extra_requirements_and_stops_repeating_calls(self):
        self.old();item=self.candidate(NEW+'每次显示隔离状态。')
        model=Mock(side_effect=lambda p,e:decision(p,e,'supplement'))
        self.assertEqual(comparison.sweep_once(comparer=model),1)
        self.assertEqual(comparison.sweep_once(comparer=model),0)
        self.assertIn('显示隔离状态',self.raw(item)['text'])
        self.assertEqual(self.raw(item)['reason'],comparison.REASONS['supplement'])
        model.assert_called_once()

    def test_invalidated_source_also_removes_archived_candidate_material(self):
        old=self.old();item=self.candidate()
        with prefs._db(True) as db:
            facts.ensure(db)
            db.execute('INSERT INTO fact_support VALUES (?,?,0,0)',(item,'source-job'))
        comparison.sweep_once(item_id=item,comparer=lambda p,e:decision(p,e))
        with prefs._db(True) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM comparison_archives').fetchone()[0],1)
            facts.invalidate(db,'source-job')
            self.assertEqual(db.execute('SELECT count(*) FROM comparison_archives').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM comparison_archive_sources').fetchone()[0],0)
        self.assertEqual(self.raw(old)['status'],'active')

    def test_historical_sweep_respects_pause_and_cooldown(self):
        self.old();self.candidate();model=Mock(side_effect=AssertionError('must not call'))
        prefs.set_enabled(False)
        self.assertEqual(comparison.sweep_once(comparer=model),0)
        prefs.set_enabled(True)
        with prefs._db(True) as db:db.execute("INSERT INTO learning_meta VALUES ('api_not_before',?)",(str(time.time()+120),))
        self.assertEqual(comparison.sweep_once(comparer=model),0)
        model.assert_not_called()

    def test_historical_sweep_failure_preserves_all_items_and_cooldown(self):
        self.old();self.candidate();before=prefs.list_items()
        self.assertEqual(comparison.sweep_once(comparer=Mock(side_effect=llm.ModelError('rate_limited',120))),0)
        self.assertEqual(prefs.list_items(),before)
        self.assertGreater(float(learning.status()['meta']['api_not_before']),time.time()+100)

    def test_historical_timeout_does_not_block_learning_queue(self):
        self.old();item=self.candidate();before=prefs.list_items()
        self.assertEqual(comparison.sweep_once(comparer=Mock(side_effect=llm.ModelError('timeout',phase='response_headers'))),0)
        self.assertEqual(prefs.list_items(),before)
        with prefs._db() as db:
            self.assertGreater(db.execute('SELECT next_attempt FROM comparison_sweeps WHERE id=?',(item,)).fetchone()[0],time.time()+50)
            self.assertFalse(db.execute("SELECT 1 FROM learning_meta WHERE key='api_not_before'").fetchone())
        self.add()
        self.assertEqual(learning.drain_once(extractor=lambda _:[]),1)

    def test_historical_sweep_rejects_concurrent_manual_confirmation(self):
        self.old();item=self.candidate()
        def compare(proposals,existing):
            prefs.save(NEW,'通用',item_id=item)
            return decision(proposals,existing)
        self.assertEqual(comparison.sweep_once(comparer=compare),0)
        self.assertEqual(self.raw(item)['status'],'active')
        self.assertEqual(self.raw(item)['manual'],1)

    def test_fact_review_keeps_source_protection_and_no_project_vote(self):
        self.old();facts.activate()
        iso=datetime.fromtimestamp(self.at,timezone.utc).isoformat()
        row=dict(id='synthetic-fact',text='用户要求以后所有项目'+NEW,document_id='conversation:session',
                 metadata=dict(harness='codex',source='chat'),fact_type='world',state='valid',
                 occurred_start=iso,updated_at=iso,mentioned_at=iso)
        with patch.object(facts.project,'key',return_value='a'*64):
            facts._ingest('codex-synthetic','测试',row,{'session':dict(cwd='synthetic')},time.time())
        def verified(rows,jobs):
            return [dict(r,verified=True,event_time=self.at,original_evidence='以后所有项目'+NEW) for r in rows]
        with patch.object(facts,'verify',side_effect=verified):
            learning.drain_once(extractor=self.rows,comparer=lambda p,e:decision(p,e,'conflict'))
        candidate=next(i for i in prefs.list_items() if i['status']=='candidate')
        self.assertEqual(candidate['projects'],0)
        with prefs._db(True) as db:
            support=db.execute('SELECT * FROM fact_support WHERE item=?',(candidate['id'],)).fetchone()
            self.assertEqual((support['explicit'],support['verified']),(0,0))
            facts.invalidate(db,support['job'])
        self.assertEqual(len(prefs.list_items()),1)


if __name__=='__main__':unittest.main()
