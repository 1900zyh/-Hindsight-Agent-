"""Provider-neutral policy experiment on an explicitly owned temporary PG.

run_probe accepts a trusted callback. This module supplies no API client. The
old pg_cost scripted baseline and its fictional token assertions are unchanged.
"""
import argparse
import asyncio
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from io import StringIO
import os
import hashlib
import json
from pathlib import Path
import socket
import sys
from time import perf_counter
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from memory_guard import Claim
from memory_guard.ledger import encode, fingerprint
from memory_guard.maintenance import Maintenance
from memory_guard.reader import read_verified
from . import pg_cost, pg_fixture
from .local_cost import SUMMARY, QUERY, _first_messages
from .provider_cost import ARMS, EVENTS, CostCapture, numeric_usage, require, read_cost

CHECKS = ('independent_source_resolve', 'independent_page_readback', 'sql_content_timestamp_references',
          'canonical_page_verify', 'zero_pending', 'history_write_count', 'actual_hook_count',
          'correction_first_answer', 'budget_settlement')


@contextmanager
def local_database_only(port):
    """Restrict this process while allowing an owned callback subprocess."""
    active = True
    def offline(event, args):
        if not active: return
        if event == 'socket.getaddrinfo' and args[0] not in (None, '127.0.0.1'):
            raise PermissionError('DNS disabled for policy fixture')
        if event == 'socket.connect' and args[1][:2] != ('127.0.0.1', port):
            if sys._getframe(1).f_code is getattr(socket.socketpair, '__code__', None): return
            raise PermissionError('Only the temporary database port is allowed')
    sys.addaudithook(offline)
    try: yield
    finally: active = False


class ProviderPolicies(pg_cost.RefreshPolicies):
    capture = None
    rows = None

    async def compare_provider_arm(self, side, batch, arm):
        from hindsight_api.engine.response_models import ReflectResult
        from memory_guard.hindsight import SourceSpec
        row = dict(batch=batch, arm=arm, database=side.database[1]['database'], bank=side.bank,
                   calls=[], events=[], passed=False, error_type=None, checks={name:False for name in CHECKS})
        self.rows.append(row)
        claim = Claim('driver', 'version');specs = {}
        side.pages.register(side.page,[claim])
        worker = Maintenance(side.ledger,daily_limit=self.capture.plan['daily_limit'],
                             per_refresh=self.capture.plan['per_refresh'])
        loop = asyncio.get_running_loop();current = None
        def generate(stage, messages, refs, retrieved=None):
            captured = self.capture.invoke(batch,arm,stage,current[0],messages,injected=list(refs),
                                           retrieved=list(refs)if retrieved is None else list(retrieved),revision=side.ledger.revision)
            row['calls'].append(captured['digest'])
            response = captured['response']
            require(response['status']=='answered' and response['finish']['complete']is True and
                    response['raw_response']is not None,'cost callback incomplete')
            usage = numeric_usage(response['usage'])
            return response['answer'].strip(),usage['total']
        def prepare(draft, maximum, key):
            refs = [specs[source] for source in draft.references]
            self.assertEqual(len({spec.value for spec in refs}),1)
            data = {'对象':claim.label(),'值':refs[0].value,'依据':draft.references}
            answer,tokens = generate('refresh',[dict(role='system',content=SUMMARY),
                                               dict(role='user',content=encode(data))],draft.references)
            return replace(draft,content=answer),tokens
        async def publish(candidate):
            refs = {specs[source].fact_id:specs[source] for source in candidate.references}
            origins = [dict(id=fact,text=spec.line) for fact,spec in refs.items()]
            side.engine.reflect_async = AsyncMock(return_value=ReflectResult(text=candidate.content,based_on={'world':origins}))
            saved = await side.refresh();side.engine.reflect_async.assert_awaited_once()
            written = side.sources.snapshot(saved,revision=candidate.revision)
            observed = await side.sources.engine.get_mental_model(side.bank,side.page,detail='full',request_context=side.sources.request)
            readback = side.sources.snapshot(observed,revision=candidate.revision)
            self.assertEqual(written,readback);self.assertEqual(set(readback.references),set(refs))
            for fact in readback.references:
                found = await side.sources.resolve(refs[fact])
                self.assertEqual((found['status'],found['fact_id']),('verified',fact))
            row['checks']['independent_source_resolve']=True
            row['checks']['independent_page_readback']=True
            return tuple(replace(snapshot,references=tuple(sorted(refs[ref].source for ref in snapshot.references)))
                         for snapshot in (written,readback))
        def commit(candidate,key):
            async def bounded():
                async with asyncio.timeout(10):return await publish(candidate)
            return asyncio.run_coroutine_threadsafe(bounded(),loop).result()
        async def dispatch():return await asyncio.to_thread(worker.step,name='Progress',prepare=prepare,commit=commit)
        delay = 0 if arm=='A'else 5
        start = perf_counter()
        try:
            for at,action,value in EVENTS:
                current = (at,action,value)
                spec = SourceSpec(side.scope,side.bank,claim,value,'doc-'+str(at),str(at),str(uuid4()))
                specs[spec.source]=spec;side.elapsed=at;mark=side.watermark+timedelta(seconds=at)
                metadata=dict(client=side.scope.client,project=side.scope.project,revision=spec.revision)
                async with side.readback.transaction():
                    await side.readback.execute('INSERT INTO documents(bank_id,id,original_text,retain_params) VALUES ($1,$2,$3,$4)',
                                               side.bank,spec.document_id,spec.line,encode({'metadata':metadata}))
                    await side.readback.execute('INSERT INTO memory_units(bank_id,id,updated_at,text,document_id) VALUES ($1,$2,$3,$4,$5)',
                                               side.bank,spec.fact_id,mark,spec.line,spec.document_id)
                source=await side.sources.resolve(spec);self.assertEqual(source['status'],'verified')
                revision=side.ledger.record(event_id=spec.document_id,expected=side.ledger.revision,action=action,delay=delay,**source['record'])
                posted=perf_counter();job,=side.pages.pending();due=int(job['due']-side.watermark.timestamp())
                self.assertEqual(due,at+(delay if action=='fact'else 0))
                event=dict(at=at,revision=revision,due=due,state='pending',virtual_wait_ms=None,sql_step_wall_ms=None,combined_ms=None)
                row['events'].append(event)
                if action=='correct':
                    self.assertTrue(side.pages.progress(spec.document_id)['old_disabled'])
                    before=await side.saved();previous=claim.label()+' = '+EVENTS[0][2]if arm=='A'else side.old
                    self.assertEqual(before['content'].strip(),previous)
                    view=await read_verified(side.ledger,side.sources,specs.values(),QUERY)
                    self.assertEqual(view['injected'],[spec.source])
                    answer,_=generate('first',_first_messages(view['context']),view['injected'],view['retrieved'])
                    row.update(first_answer=answer,first_wall_ms=round((perf_counter()-posted)*1000,3))
                    self.assertEqual(answer,value);self.assertEqual(await side.saved(),before)
                    row['checks']['correction_first_answer']=True
                if due>at:
                    before=await side.saved();self.assertEqual(await dispatch(),'idle');self.assertEqual(await side.saved(),before)
                    if at==0:continue
                    side.elapsed=due-.001;self.assertEqual(await dispatch(),'idle');side.elapsed=due
                step=perf_counter();event['state']=await dispatch();self.assertEqual(event['state'],'verified')
                saved=await side.saved();event['sql_step_wall_ms']=round((perf_counter()-step)*1000,3)
                self.assertEqual(saved['last_memory_seen_at'],mark);self.assertEqual(saved['content'].strip(),spec.line)
                self.assertIsNone(saved['last_refresh_failed_at'])
                import json
                refs=json.loads(saved['reflect_response'])['based_on']['world']
                self.assertEqual({ref['id']for ref in refs},{entry.fact_id for entry in specs.values()if entry.value==value})
                event.update(virtual_wait_ms=(due-at)*1000,combined_ms=round((due-at)*1000+(perf_counter()-posted)*1000,3),
                             readback=dict(content=saved['content'].strip(),references=sorted(ref['id']for ref in refs)))
                row['checks']['sql_content_timestamp_references']=True
                row['checks']['canonical_page_verify']=True
            if arm=='B':
                with side.ledger.connect()as db:row['events'][0]['state']=db.execute('SELECT state FROM jobs WHERE rev=1').fetchone()[0]
            self.assertEqual([event['state']for event in row['events']],['verified'if arm=='A'else'superseded','verified','verified'])
            writes=3 if arm=='A'else 2
            row.update(maintenance=worker.usage(),persisted_writes=len(await side.content_history()),pending=len(side.pages.pending()),
                       hook_calls=side.hook.await_count)
            selected=[call for call in self.capture.attempts if (call['request']['batch'],call['request']['arm'])==(batch,arm)]
            total=sum(numeric_usage(call['response']['usage'])['total']for call in selected if call['request']['stage']=='refresh')
            self.assertEqual(row['maintenance'],dict(charged=total,requests=writes,uncertain=0))
            self.assertEqual(row['pending'],0);self.assertEqual(row['persisted_writes'],writes);self.assertEqual(row['hook_calls'],writes)
            for name in ('zero_pending','history_write_count','actual_hook_count','budget_settlement'):row['checks'][name]=True
            row['passed']=True
        except Exception as error:
            row['error_type']=type(error).__name__
            row.update(maintenance=worker.usage(),persisted_writes=len(await side.content_history()),pending=len(side.pages.pending()),
                       hook_calls=side.hook.await_count)
        finally:row['whole_arm_wall_ms']=round((perf_counter()-start)*1000,3)
        return row

    async def test_provider_cost_policies_abba(self):
        with patch.dict(os.environ,dict(HINDSIGHT_API_OPERATION_VALIDATOR_EXTENSION='memory_guard.validator:CandidateValidator',
                                       HINDSIGHT_API_ENABLE_MENTAL_MODEL_HISTORY='true')):
            for batch,arm in ARMS:
                try:
                    side=await self.make_side('provider_cost_'+batch.lower()+'_'+arm.lower())
                    await self.compare_provider_arm(side,batch,arm)
                except Exception as error:
                    if not any((row['batch'],row['arm'])==(batch,arm)for row in self.rows):
                        self.rows.append(dict(batch=batch,arm=arm,calls=[],events=[],passed=False,error_type=type(error).__name__,checks={name:False for name in CHECKS}))
            self.assertEqual(len(self.rows),4)
            self.assertTrue(all(row['passed']for row in self.rows))


def run_probe(pg_bin, callback, output, *, source_files, provider_identity, collector, settings, check_source, simulated):
    """Run new explicit provider experiment, retaining failures in new files."""
    capture=CostCapture(source_files,provider_identity,collector,settings,callback,output,check_source=check_source,simulated=simulated)
    rows=[];log=StringIO();result=None
    keep={'SYSTEMROOT','WINDIR','PATH','PATHEXT','COMSPEC','TEMP','TMP','LANG','LC_ALL', 'MEMORY_GUARD_TEST_SOCKETPAIR'}
    env={key:value for key,value in os.environ.items()if key.upper()in keep}
    env.update(HINDSIGHT_API_EMBEDDINGS_PROVIDER='tei',HINDSIGHT_API_RERANKER_PROVIDER='rrf',
               HINDSIGHT_API_MIGRATION_CONCURRENCY='1',HINDSIGHT_API_MIGRATION_ISOLATION='false',
               HINDSIGHT_API_ENABLE_AUTO_CONSOLIDATION='false',HINDSIGHT_API_LLM_MAX_RETRIES='0',
               HINDSIGHT_API_ENABLE_TEMPORAL_RETRIEVAL='false',HINDSIGHT_API_ENABLE_GRAPH_RETRIEVAL='false',
               HINDSIGHT_API_CONSOLIDATION_MAX_ATTEMPTS='1',PYTHON_DOTENV_DISABLED='1',HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1')
    started=perf_counter()
    try:
        with patch.dict(os.environ,env,clear=True),pg_fixture._cluster(Path(pg_bin).resolve(strict=True))as database:
            with local_database_only(database[1]['port']):
                os.environ.update({key:str(database[0].parent)for key in('HOME','USERPROFILE','APPDATA','LOCALAPPDATA')})
                case=ProviderPolicies('test_provider_cost_policies_abba')
                case.database,case.capture,case.rows=database,capture,rows
                result=unittest.TextTestRunner(stream=log,verbosity=2).run(unittest.TestSuite([case]))
        value=capture.finish(rows)
        with Path(output).with_suffix('.fixture.log').open('x',encoding='utf8')as stream:stream.write(log.getvalue())
        return dict(evidence=value,fixture_passed=result.wasSuccessful(),wall_seconds=perf_counter()-started)
    finally:capture.close()


class ProviderCostIntegration(unittest.TestCase):
    pg_bin=None
    evidence=[]
    def exercise(self,mode):
        root=Path(__file__).resolve().parent.parent
        files={str(path.relative_to(root)).replace(chr(92),'/'):hashlib.sha256(path.read_bytes()).hexdigest()
               for folder in('memory_guard','tests_guard')for path in(root/folder).rglob('*')
               if path.is_file()and path.suffix in('.py','.mjs','.json')}
        def source():return fingerprint({name:hashlib.sha256((root/name).read_bytes()).hexdigest()for name in files})
        calls=0
        def provider(payload):
            nonlocal calls
            calls+=1;messages=payload['messages']
            if len(messages)==2:
                data=json.loads(messages[-1]['content']);answer=data['对象']+' = '+data['值'];output=6
            else:answer='7';output=1
            usage=dict(prompt_tokens=200,completion_tokens=output,total_tokens=200+output,prompt_tokens_details=dict(cached_tokens=0))
            if calls==1 and mode=='missing':usage=None
            if calls==1 and mode=='over-budget':usage=dict(prompt_tokens=1100,completion_tokens=output,total_tokens=1100+output)
            return dict(status='answered',answer=answer,raw_response=dict(scripted=True,usage=usage),
                        provider_request_id='scripted-'+str(calls),finish=dict(reason='stop',complete=True),usage=usage)
        with TemporaryDirectory(prefix='guard-provider-cost-')as folder:
            output=Path(folder)/'cost.json'
            result=run_probe(self.pg_bin,provider,output,source_files=files,
                provider_identity=dict(provider='scripted-fixture',model='scripted',revision='v1',version_pinning='reported'),
                collector=dict(name='provider-cost-engine-test',version=mode),settings=dict(max_completion_tokens=502),
                check_source=source,simulated=True)
            value=result['evidence'];summary=read_cost(output)
            self.assertEqual(summary,value['summary']);self.assertEqual(summary['planned_calls'],14)
            if mode=='normal':
                self.assertTrue(result['fixture_passed']);self.assertTrue(summary['passed'])
                self.assertEqual(summary['attempted_calls'],14)
                self.assertEqual(summary['policies']['A']['total_tokens'],1638)
                self.assertEqual(summary['policies']['B']['total_tokens'],1226)
                expected=(True,14,0,0)
            else:
                self.assertFalse(result['fixture_passed']);self.assertFalse(summary['passed'])
                self.assertEqual(summary['attempted_calls'],11)
                first=value['arms'][0]
                self.assertEqual((first['persisted_writes'],first['pending']),(0,1))
                self.assertEqual(first['maintenance']['uncertain'],1 if mode=='missing'else 0)
                self.assertEqual(first['maintenance']['charged'],1024 if mode=='missing'else 1106)
                expected=(False,11,first['maintenance']['charged'],first['maintenance']['uncertain'])
            self.evidence.append(dict(stage='provider-neutral-cost-actual-pg',mode=mode,temporary_pg=True,
                real_engine=True,independent_readback=True,providers='scripted',real_model_calls=0,
                engineering_probe_passed=expected[0],captured_calls=expected[1],first_failed_charge=expected[2],
                first_failed_uncertain=expected[3],virtual_queue=True,price=None,provider_bill=None,
                monetary_savings=None,formal_acceptance=False))
    def test_scripted_actual_usage_and_independent_sql_readback(self):self.exercise('normal')
    def test_missing_usage_preserves_reservation_and_prevents_write(self):self.exercise('missing')
    def test_over_budget_actual_usage_settles_and_prevents_write(self):self.exercise('over-budget')


def load_tests(loader,tests,pattern):
    return unittest.TestSuite(ProviderCostIntegration(name)for name in loader.getTestCaseNames(ProviderCostIntegration))

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pg-bin',type=Path,required=True)
    options=parser.parse_args();ProviderCostIntegration.pg_bin=options.pg_bin.resolve(strict=True)
    from .structured_results import CompletionRunner
    result=unittest.main(argv=[sys.argv[0]],verbosity=2,exit=False,testRunner=CompletionRunner).result
    if not result.wasSuccessful()or result.skipped:raise SystemExit(1)
    for row in ProviderCostIntegration.evidence:print('# guard-evidence '+json.dumps(row,ensure_ascii=False))
