"""Synthetic corrections through real Hindsight 1.4.1 storage and recovery.

The language and embedding replies come from pg_reprocess and pg_flow. The
temporary cluster, task executor, page validator, observation consolidation,
retrieval and recovery run locally. No SQL fixture writes are needed.
"""
import argparse
import asyncio
from dataclasses import asdict, replace
import json
import logging
import os
from pathlib import Path
import socket
import subprocess
import sys
import unittest
from unittest.mock import patch
from uuid import uuid4

from . import pg_flow, pg_reprocess
from .pg_refresh import _cluster
from memory_guard import Claim, Ledger, Scope
from memory_guard.hindsight import HindsightSources
from memory_guard.pages import Pages
from memory_guard.privacy import PrivacyStore
from memory_guard.reader import read_verified, stream, stream_verified
from memory_guard.recovery import recover_project
from memory_guard.retrieval import RecallGate


# Commit exactly the verified source supplied by the parent, then interrupt
# the process without giving it an opportunity to refresh the page.
_COMMIT = '''
import json, os, sys
def offline(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo'):
        raise PermissionError('no network for ledger writer')
sys.addaudithook(offline)
sys.path.insert(0, sys.argv[1])
from memory_guard import Claim, Ledger, Scope
record = json.load(sys.stdin)
record['claim'] = Claim(**record['claim'])
scope = record['source_scope'] = Scope(**record['source_scope'])
ledger = Ledger(sys.argv[2], scope)
ledger.record(event_id='errata', action='correct', expected=1, **record)
os._exit(73)
'''


class CorrectionCycle(pg_reprocess.Reprocess):
    evidence = []
    package = None
    refresh = pg_flow.SourceFlow.refresh
    write = pg_flow.SourceFlow.write
    candidate = staticmethod(pg_flow.SourceFlow.candidate)

    async def asyncSetUp(self):
        if self.database is None:
            self.skipTest('Use pg_cycle with an isolated cluster')
        asyncio.get_running_loop().slow_callback_duration = 30
        self.bank = str(uuid4())
        self.client = 'dsh' if self._testMethodName.endswith('_dsh') else 'codex'
        self.ledger = Ledger(self.database[0].parent / ('guard-' + self.client),
                             Scope(self.client, self.bank), create=True)
        self.scope = self.ledger.scope
        await self.open_engine()

    async def client_host(self, root, helper, *args):
        if self.package is None:
            raise ValueError('a reviewed coding-agents fixture is required')
        root.mkdir()
        helper = Path(__file__).with_name(helper)
        env = {k: v for k, v in os.environ.items() if k.upper() in {'PATH', 'SYSTEMROOT', 'WINDIR', 'MEMORY_GUARD_TEST_SOCKETPAIR'}}
        for key in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'TMP', 'TEMP', 'TMPDIR'):
            env[key] = str(root)
        child = await asyncio.create_subprocess_exec(
            'node', str(helper), str(root), str(self.package), sys.executable,
            self.client, self.scope.project, *args, cwd=root, env=env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))

        async def close():
            child.stdin.close()
            drain = asyncio.create_task(child.communicate())
            try:
                await asyncio.wait_for(asyncio.shield(drain), 8)
            except asyncio.TimeoutError:
                if child.returncode is None:
                    child.kill()
                await asyncio.wait_for(drain, 8)
                self.fail(f'{self.client} client copy did not exit after input closed')
            self.assertEqual(child.returncode, 0, f'{self.client} client copy did not close cleanly')

        self.addAsyncCleanup(close)
        return child

    async def client_read(self, child, phase, expected):
        from memory_guard.host_reader import VerifiedHostReader
        from memory_guard.reader import _state

        reader = VerifiedHostReader(self.ledger, self.sources, self.manifest)
        records = []
        for session in ('same', 'new'):
            data = dict(type='read', home=str(self.ledger.directory.parent.parent), phase=phase, session=session,
                        expected=expected.value if expected else '待核验', source=expected.source if expected else None,
                        authority=expected.document_id if expected else None)
            child.stdin.write((json.dumps(data) + '\n').encode())
            await child.stdin.drain()
            label = f'{self.client} {phase} {session}'
            lookups = []
            try:
                async with asyncio.timeout(20):
                    while True:
                        row = await child.stdout.readline()
                        self.assertTrue(row, f'{label} exited during tool readback')
                        envelope = json.loads(row)
                        if envelope['type'] == 'reading':
                            receipt = envelope['receipt']
                            break
                        if envelope['type'] == 'default-control':
                            self.assertEqual((phase, session), ('initial', 'same'))
                            self.assertFalse(hasattr(self, 'defaultControl'))
                            self.defaultControl = envelope['receipt']
                            continue
                        self.assertEqual(envelope['type'], 'lookup')
                        request = envelope['request']
                        lookups.append(request['operation'])
                        value = await reader.request(**request)
                        child.stdin.write((json.dumps(dict(type='lookup-result', data=value)) + '\n').encode())
                        await child.stdin.drain()
            except asyncio.TimeoutError as exc:
                raise AssertionError(f'{label} readback timed out after {lookups}') from exc
            self.assertEqual(lookups, ['context', 'revision'] * 4)
            self.assertEqual((receipt['phase'], receipt['session'], receipt['revision']), (phase, session, _state(self.ledger)))
            records.append(receipt)
        return records

    def reopen(self, home):
        from hindsight_api.models import RequestContext
        from memory_guard.validator import CandidateValidator

        self.ledger = Ledger(home, self.scope)
        self.pages = Pages(self.ledger)
        self.request = RequestContext(internal=True)
        self.sources = HindsightSources(self.engine, self.request, self.scope, self.bank)
        validator = CandidateValidator({})
        validator.bind_page(self.bank, self.page, self.pages)
        self.engine._operation_validator = validator

    async def correct_and_exit(self, old):
        corrected = replace(old, document_id='errata', value='7', revision='r2', kind='user')
        self.script.lines.append(corrected.line)
        metadata = dict(client=self.scope.client, project=self.scope.project, revision=corrected.revision)
        document = dict(content=corrected.line, document_id=corrected.document_id, metadata=metadata)
        [[key]] = await self.engine.retain_batch_async(self.bank, [document], request_context=self.request)
        fixed = replace(corrected, fact_id=key)
        result = await self.sources.resolve(fixed)
        self.assertEqual(result['status'], 'verified')
        record = result['record']
        payload = dict(record, claim=asdict(record['claim']), source_scope=asdict(record['source_scope']))
        child = await asyncio.to_thread(subprocess.run, [sys.executable, '-I', '-B', '-X', 'utf8', '-c', _COMMIT,
                                       str(Path(__file__).resolve().parents[1]), str(self.home)],
                                       cwd=self.home, input=json.dumps(payload), capture_output=True,
                                       encoding='utf8', timeout=15,
                                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.assertEqual(child.returncode, 73, child.stderr)
        self.assertEqual(self.ledger.revision, 2)
        return fixed

    async def verified_page(self, spec):
        saved = await self.write(spec)
        self.assertEqual(saved.references, (spec.fact_id,))
        result = await self.sources.verify_page(self.pages, saved, [spec])
        self.assertEqual(result, dict(status='verified', context=spec.line, sources=[spec.source]))
        self.assertTrue(self.pages.current(saved)['verified'])
        self.assertFalse(self.pages.pending())
        return saved

    def check_value(self, output, expected):
        refs = [expected.source] if expected else []
        self.assertEqual((output['retrieved'], output['injected']), (refs, refs))
        item = json.loads(output['context'].splitlines()[-1])
        self.assertEqual(item['对象'], 'driver / version')
        if expected:
            self.assertEqual((item['状态'], item['值'], item['依据'], item['修订']),
                             ('已核验', expected.value, refs, expected.document_id))
            if expected.kind == 'user':
                self.assertTrue(item['更正'])
        else:
            self.assertEqual(item['状态'], '待核验')
            self.assertNotIn('值', item)
        if not expected or expected.kind == 'user':
            self.assertNotIn(self.old.source, output['context'])
            self.assertNotIn(self.old.line, output['context'])
            self.assertNotIn('"值":"6"', output['context'])

    async def check_inputs(self, expected, *, session=None):
        result = await read_verified(self.ledger, self.sources, self.manifest, 'version')
        self.check_value(result, expected)
        gate = RecallGate(self.ledger, self.sources, self.manifest)
        query = 'driver 当前版本号是多少？'
        mixed = await gate.recall(query, mixed=True)
        self.assertEqual(mixed['status'], 'ok')
        self.check_value(mixed, expected)
        current = await gate.recall(query)
        self.assertEqual(current['status'], 'ok')
        self.check_value(current, expected)
        if session:
            # The observation index still has only the old value, in both sessions.
            raw = await self.engine.recall_async(self.bank, query, fact_type=['observation'], max_tokens=2000,
                                                 request_context=self.request)
            hit, = raw.results
            self.assertEqual((hit.id, hit.text), (self.old_observation['id'], self.old_observation['text']))
            baseline = await gate.recall(query, overlay=False)
            self.assertEqual(baseline['status'], 'ok')
            self.check_value(baseline, None)
            self.assertEqual(current['amendments'], [expected.source])
            self.assertFalse(baseline['amendments'])
            self.assertFalse(current['lineage'])  # The old observation does not support 7.
            for pure, output in ((False, current), (True, baseline)):
                stage = f'before-merge-{session}' + ('-baseline' if pure else '')
                self.evidence.append(dict(scenario='M017', stage=stage, query=query, session=session,
                                          pureObservation=pure, mixed=False, rawObservationIds=[hit.id],
                                          **{key: output[key] for key in ('context', 'injected', 'retrieved',
                                                                          'amendments')}))
        return result

    async def warm(self, backup):
        self.home = self.ledger.directory.parent.parent
        self.page = 'status'
        self.args = self.bank, self.page
        self.reopen(self.home)
        with PrivacyStore(self.ledger.directory.parent / 'privacy.sqlite3', self.scope.client):
            pass
        self.pages.register(self.page, [Claim('driver', 'version')])
        self.old = await self.retain('driver', '6')
        self.old_observation, cached = await self.observe(self.old)
        self.check_value(cached, self.old)
        await self.engine.create_mental_model(self.bank, 'Progress', 'version', 'Pending',
                                              mental_model_id=self.page, request_context=self.request)
        old_page = await self.verified_page(self.old)
        self.ledger.backup(backup)
        return old_page, cached

    async def test_M017_M080_M084_M085_M087_correction_cycle(self):
        from hindsight_api.engine.memory_engine import MentalModelRefreshError

        root = self.database[0].parent
        backup = root / 'before-correction.sqlite3'
        old_page, cached = await self.warm(backup)

        # Leave the old refresh waiting for its scripted answer, then commit the
        # correction from a different process while this request still has 6.
        started, release = asyncio.Event(), asyncio.Event()

        async def delayed(**kwargs):
            started.set()
            await release.wait()
            return self.candidate(self.old.fact_id, self.old.line)

        self.engine.reflect_async = delayed
        async with asyncio.timeout(35):
            job = asyncio.create_task(self.refresh())
            try:
                await started.wait()
                fixed = await self.correct_and_exit(self.old)
                self.manifest = [self.old, fixed]
                same = await self.check_inputs(fixed, session='same')
                self.assertNotEqual(cached['revision'], same['revision'])
                self.assertIn('已变更', next(stream(self.ledger, cached, [self.old.line])))
                self.assertEqual(self.pages.current(old_page)['context'], fixed.line)
                self.assertFalse(self.pages.current(old_page)['verified'])
            except BaseException:
                job.cancel()
                await asyncio.gather(job, return_exceptions=True)
                raise
            release.set()
            with self.assertRaises(MentalModelRefreshError) as rejected:
                await job
            self.assertEqual(rejected.exception.reason, 'candidate_rejected')
        previous = self.request
        self.reopen(self.home)
        self.assertIsNot(self.request, previous)
        saved = await self.db.fetchrow('''SELECT content, reflect_response->>'refresh_skipped' AS reason
            FROM mental_models WHERE bank_id=$1 AND id=$2''', *self.args)
        self.assertEqual((saved['content'], saved['reason']), (old_page.content, 'candidate_rejected'))
        progress = self.pages.progress('errata')
        self.assertTrue(progress['old_disabled'] and progress['saved'])
        self.assertFalse(progress['pages_verified'])
        self.assertEqual([(r['rev'], r['state']) for r in self.pages.pending()], [(2, 'pending')])
        self.assertEqual(await self.sources.verify_page(self.pages, old_page, [self.old]),
                         dict(status='superseded', context=''))
        await self.check_inputs(fixed, session='new')

        # Re-run the obsolete document itself, while the corrected document
        # and its authoritative revision stay unchanged.
        before = len(self.script.calls)
        await self.engine.reprocess_document(self.bank, self.old.document_id, request_context=self.request)
        self.assertEqual(self.script.calls[before:], ['retain_extract_facts'])
        stale = await self.sources.resolve(self.old)
        self.assertEqual(stale['status'], 'verified')
        self.assertNotEqual(stale['fact_id'], self.old.fact_id)
        self.assertEqual(stale['source'], self.old.source)
        self.assertIsNone(await self.engine.get_memory_unit(self.bank, self.old_observation['id'],
                                                           request_context=self.request))
        with self.assertRaisesRegex(ValueError, 'explicit revision required'):
            self.ledger.record(event_id='reextracted', **stale['record'])
        self.assertEqual(self.ledger.revision, 2)
        await self.engine.run_consolidation(self.bank, request_context=self.request)
        observations = await self.engine.list_memory_units(self.bank, state='valid', fact_type='observation',
                                                            request_context=self.request)
        both, = observations['items']
        self.assertIn(self.old.line, both['text'])
        self.assertIn(fixed.line, both['text'])
        row = await self.engine.get_memory_unit(self.bank, both['id'], request_context=self.request)
        self.assertCountEqual(row['source_memory_ids'], [fixed.fact_id, stale['fact_id']])
        await self.check_inputs(fixed)
        written = await self.verified_page(fixed)
        self.assertTrue(self.pages.progress('errata')['pages_verified'])

        restored = root / 'restored'
        recover_project(self.ledger, backup, restored, expected=2)
        self.reopen(restored)
        self.assertFalse(self.pages.current(old_page)['verified'])
        self.assertFalse(self.pages.progress('errata')['pages_verified'])
        self.assertEqual((await self.sources.verify_page(self.pages, written, [fixed]))['status'], 'verified')
        recovered = await self.check_inputs(fixed)

        # Lose the original between two sends. The live stream has to catch
        # this before the local reader even sees a hold or revision change.
        self.assertEqual(recovered['live_sources'], [fixed.source])
        live = stream_verified(self.ledger, recovered, ['版本', fixed.line], self.sources, self.manifest)
        self.assertEqual(await anext(live), '版本')
        deleted = await self.engine.delete_document(fixed.document_id, self.bank, request_context=self.request)
        self.assertEqual(deleted['document_deleted'], 1)
        self.assertIn('实时核验', next(stream(self.ledger, recovered, [fixed.line])))
        warning, = [chunk async for chunk in live]
        self.assertIn('核验', warning)
        self.assertNotIn(fixed.line, warning)
        missing = await read_verified(self.ledger, self.sources, self.manifest, 'version')
        self.check_value(missing, None)
        self.assertEqual(missing['source_failures'], {fixed.source: 'missing_document'})
        self.assertNotEqual(missing['revision'], recovered['revision'])
        self.assertEqual(self.pages.current(written)['context'], '')
        self.assertFalse(self.pages.current(written)['verified'])
        self.assertTrue(self.pages.progress('errata')['old_disabled'])
        failure = await self.sources.verify_page(self.pages, written, [fixed])
        self.assertEqual(failure, dict(status='missing_document', context=''))
        self.assertEqual(self.pages.current(written)['context'], '')
        self.assertFalse(self.pages.progress('errata')['pages_verified'])
        await self.engine.run_consolidation(self.bank, request_context=self.request)
        remaining = await self.engine.list_memory_units(self.bank, state='valid', fact_type='observation',
                                                        request_context=self.request)
        raw, = remaining['items']
        self.assertEqual(raw['text'], self.old.line + '.')
        self.reopen(restored)
        pending = await self.check_inputs(None)
        self.assertEqual(pending['source_failures'], {fixed.source: 'missing_document'})
        self.assertEqual((await self.sources.resolve(self.old))['fact_id'], stale['fact_id'])
        self.assertTrue(self.pages.progress('errata')['old_disabled'])
        self.assertIn('已变更', next(stream(self.ledger, recovered, [fixed.line])))
        self.evidence.append(dict(scenario='M017', stage='cycle', stages=['M080', 'M084', 'M085', 'M087'],
                                  providers='scripted', rawAfterLoss=raw['text'], liveStreamAfterLoss=warning,
                                  initial=self.old.value, afterCorrection=fixed.value, oldFactReplaced=True,
                                  oldProposal=rejected.exception.reason, childExit=73, rawObservation=both['text'],
                                  afterRestore=recovered['context'], afterLoss=pending['context']))

    async def test_M029_M035_experience(self):
        await self.exercise_experience()

    async def test_M029_M035_experience_dsh(self):
        await self.exercise_experience()

    async def read_host_surfaces(self, reader, child, phase, session, question):
        from memory_guard.reader import _state

        home = self.ledger.directory.parent.parent
        data = dict(type='read', home=str(home), phase=phase, session=session, query=question)
        child.stdin.write((json.dumps(data) + '\n').encode())
        await child.stdin.drain()
        label = f'{self.client} {phase} {session}'
        lookups = []
        try:
            async with asyncio.timeout(20):
                while True:
                    row = await child.stdout.readline()
                    self.assertTrue(row, f'{label} exited during readback')
                    envelope = json.loads(row)
                    if envelope['type'] == 'reading':
                        receipt = envelope['receipt']
                        break
                    self.assertEqual(envelope['type'], 'lookup')
                    request = envelope['request']
                    lookups.append((request['operation'], request['query']))
                    value = await reader.request(**request)
                    child.stdin.write((json.dumps(dict(type='lookup-result', data=value)) + '\n').encode())
                    await child.stdin.drain()
        except asyncio.TimeoutError as exc:
            raise AssertionError(f'{label} readback timed out after {lookups}') from exc

        codex_start = self.client == 'codex' and session == 'new'
        blank = [('context', ''), ('revision', '')]
        question_pair = [('context', question), ('revision', '')]
        self.assertEqual(lookups, (blank if codex_start else []) + question_pair * 4 + blank, label)
        self.assertEqual((receipt['phase'], receipt['session'], receipt['revision']),
                         (phase, session, _state(self.ledger)), label)
        self.assertIs(receipt['pageClear'], True, label)
        self.assertIs(receipt['startClear'], True if codex_start else None, label)
        return receipt

    async def exercise_experience(self):
        from .test_experience_chain import ACTION, CHECK, DIRECTION, ISSUE, PROOF
        from memory_guard.experience import ExperienceRequest
        from memory_guard.host_reader import VerifiedHostReader
        from memory_guard.tasks import TaskStore

        root = self.database[0].parent
        privacy_path = self.ledger.directory.parent / 'privacy.sqlite3'
        store = TaskStore(self.ledger.directory / 'tasks.sqlite3', self.client, self.scope.project)
        origin = 'synthetic-experience-origin'
        with PrivacyStore(privacy_path, self.client) as privacy:
            ref = privacy.turn_ref(origin)
        editor = '编辑器'
        known = dict(build='1.0', attempt=1)
        live, component = known, editor
        question = ISSUE + '，应该怎么排查？'
        failed_proof = 'retest-failed-02'
        fields = dict(component=editor, version=known['build'], environment=known, direction=DIRECTION,
                      attempt=ACTION, verification=CHECK, origin='test', turn_ref=ref)
        self.assertIsInstance(store.record_experience(ISSUE, **fields, result='success', evidence=PROOF), int)

        def lookup(query):
            if query == question:
                return ExperienceRequest(scope=self.scope, issue=ISSUE, component=component,
                                         version=live.get('build', ''), environment=dict(live), direction=DIRECTION)
            return None

        reader = VerifiedHostReader(self.ledger, self.sources, (), experience_lookup=lookup)
        child = await self.client_host(root / ('experience-host-' + self.client), 'pg_experience.mjs')
        readings = []
        for phase, component, live, status in (
            ('known', editor, known, '已验证'),
            ('changed', editor, dict(known, build='2.0'), '仅排查'),
            ('component', '预览器', known, '仅排查'),
            ('unknown', editor, dict(attempt=1), '仅排查'),
            ('retry', editor, dict(known, attempt=2), '仅排查'),
            ('failed', editor, known, '复测失败'),
            ('withdrawn', editor, known, '待核验'),
        ):
            if phase == 'failed':
                self.assertIsInstance(store.record_experience(ISSUE, **fields, result='failure',
                                                               evidence=failed_proof), int)
            if phase == 'withdrawn':
                with PrivacyStore(privacy_path, self.client) as privacy:
                    privacy.block(origin)
            expected = {'状态': status, '允许执行': False}
            if phase != 'withdrawn':
                expected['方向'] = DIRECTION
            if phase == 'known':
                expected.update({'方法': ACTION, '复测': CHECK, '依据': PROOF})
            for session in ('same', 'new'):
                receipt = await self.read_host_surfaces(reader, child, phase, session, question)
                label = f'{self.client} {phase} {session}'
                self.assertEqual(receipt['observations'],
                                 {name: expected for name in ('hook', 'search', 'recall', 'reflect')}, label)
                answer = receipt['answer']
                self.assertNotIn('已经自动', answer, label)
                self.assertNotIn(failed_proof, answer, label)
                if phase == 'known':
                    for phrase in (DIRECTION, ACTION, CHECK, PROOF, '另查授权'):
                        self.assertIn(phrase, answer, label)
                else:
                    for phrase in (ACTION, CHECK, PROOF):
                        self.assertNotIn(phrase, answer, label)
                    self.assertIn('不得执行', answer, label)
                    if phase == 'withdrawn':
                        self.assertIn('待核验', answer, label)
                        self.assertNotIn(DIRECTION, answer, label)
                    else:
                        self.assertIn(DIRECTION, answer, label)
                readings.append(receipt)
        self.assertEqual(self.script.calls, [])
        self.evidence.append(dict(scenario='M029', stage='experience-read', client=self.client,
                                  package='0.10.1', modelCalls=0, writeTools=0, binding='trusted-host-read',
                                  transport='mcp-stdio' if self.client == 'codex' else 'dsh-native', readings=readings))

    async def test_M010_M035_task_resume(self):
        await self.exercise_task_resume()

    async def test_M010_M035_task_resume_dsh(self):
        await self.exercise_task_resume()

    async def exercise_task_resume(self):
        from memory_guard.host_reader import VerifiedHostReader
        from memory_guard.task_resume import TaskResumeRequest
        from memory_guard.tasks import TaskStore

        root = self.database[0].parent / ('resume-host-' + self.client)
        child = await self.client_host(root, 'pg_resume.mjs')
        self.assertEqual(json.loads(await asyncio.wait_for(child.stdout.readline(), 20)), {'type': 'checkout-ready'})
        work = root / 'checkout'
        env = dict(os.environ, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_CEILING_DIRECTORIES=str(root), GIT_TERMINAL_PROMPT='0', GIT_ALLOW_PROTOCOL='')
        store = TaskStore(self.ledger.directory / 'tasks.sqlite3', self.client, self.scope.project)
        builds, readings, starts = [], [], []

        def git(*args):
            command = ['git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                       '-c', 'core.hooksPath=' + str(root / 'no-hooks'), *args]
            return subprocess.run(command, cwd=work, env=env, check=True, capture_output=True,
                                  encoding='utf-8', timeout=5).stdout.strip()

        def commit(value):
            (work / 'input.txt').write_text(value, encoding='utf-8')
            git('add', '--', 'input.txt')
            git('commit', '--quiet', '-m', value)
            self.assertEqual(git('show', 'HEAD:input.txt'), value)
            builds.append(git('rev-parse', 'HEAD'))

        def saved(rev, **changes):
            result = store.checkpoint('verify', changes, session='original', expected_revision=rev,
                                      event_id=f'checkpoint-{rev + 1}')
            self.assertEqual(result['status'], 'saved')

        def verified(proof):
            return dict(environment=dict(branch='feature', build=builds[-1], attempt=1),
                        test=dict(build=builds[-1], attempt=1, status='passed', evidence=proof),
                        progress='本地校验通过', evidence=[proof])

        def probe(run):
            self.assertEqual(run, current_run)
            probes.append(run['id'])
            if process.returncode is None:
                return dict(run, status='running')
            self.assertEqual(process.returncode, 0)
            return dict(run, status='exited', evidence=run_receipt)

        def lookup(query):
            self.assertEqual(query, question)
            live = dict(branch=git('branch', '--show-current'), attempt=2 if phase == 'retry' else 1)
            if phase != 'unknown':
                live['build'] = git('rev-parse', 'HEAD')
            return TaskResumeRequest(scope=self.scope, task_id=None if phase == 'choose' else 'verify',
                                     environment=live, probe=probe, session='original' if session == 'same'
                                     else 'new-' + phase)

        git('init', '--quiet', '--initial-branch=feature')
        commit('first')
        saved(0, title='构建验证', constraints=['不得发布'], risk='只读复查', authorization_source='old-grant',
              allowed_actions=['internal-action'], **verified('first-proof'))
        sibling = store.checkpoint('audit', dict(title='资料核对', goal='隐藏目标', progress='隐藏进度',
                                                  authorization_source='audit-grant', evidence=['audit-proof']),
                                   expected_revision=0, event_id='audit-start')
        self.assertEqual(sibling['status'], 'saved')
        reader = VerifiedHostReader(self.ledger, self.sources, (), task_lookup=lookup)
        for phase, status in (('choose', 'choose'), ('known', 'ready'), ('branch', 'verify'),
                              ('build', 'verify'), ('retry', 'verify'), ('unknown', 'verify'),
                              ('running', 'track'), ('lost', 'verify'), ('exited', 'read_result')):
            if phase == 'branch':
                git('switch', '--quiet', '-c', 'release')
            elif phase == 'build':
                git('switch', '--quiet', 'feature')
                commit('second')
                self.assertNotEqual(*builds)
            elif phase == 'retry':
                saved(1, **verified('second-proof'))
            elif phase == 'running':
                # One external fixture run. The host probe can only observe it.
                process = await asyncio.create_subprocess_exec(
                    sys.executable, '-I', '-B', '-c', "print('ready',flush=True);input();print('run-proof')",
                    cwd=work, env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                starts.append(process.pid)

                async def stop():
                    if process.returncode is None:
                        process.kill()
                    await asyncio.wait_for(process.wait(), 5)

                self.addAsyncCleanup(stop)
                self.assertEqual((await asyncio.wait_for(process.stdout.readline(), 5)).strip(), b'ready')
                current_run = dict(id=str(process.pid), build=builds[-1], attempt=1, status='running')
                saved(2, run=current_run, test={}, progress='验证中', evidence=[])
            elif phase == 'lost':
                process.stdin.write(b'finish\n')
                await process.stdin.drain()
                process.stdin.close()
                self.assertEqual(await asyncio.wait_for(process.wait(), 5), 0)
                # The process exited. Its result has not reached the host yet.
                run_receipt = ''
            elif phase == 'exited':
                run_receipt = (await asyncio.wait_for(process.stdout.readline(), 5)).decode().strip()
                self.assertEqual(run_receipt, 'run-proof')
            question = '继续' if phase == 'choose' else '继续上次的验证'
            for session in ('same', 'new'):
                probes = []
                row = await self.read_host_surfaces(reader, child, phase, session, question)
                row['probeCalls'] = len(probes)
                self.assertEqual(len(probes), 8 if phase in ('running', 'lost', 'exited') else 0)
                self.check_resume_read(row, phase, status)
                readings.append(row)
        self.assertEqual(len(starts), 1)
        self.assertEqual(self.script.calls, [])
        self.assertEqual(len(store.history('verify')), 3)
        self.evidence.append(dict(scenario='M035', stage='task-resume', client=self.client,
                                  package='0.10.1', modelCalls=0, writeTools=0, binding='trusted-host-read',
                                  transport='mcp-stdio' if self.client == 'codex' else 'dsh-native',
                                  processStarts=len(starts), processExit=process.returncode,
                                  gitBuilds=builds, readings=readings))

    def check_resume_read(self, row, phase, status):
        label = f"{self.client} {phase} {row['session']}"
        record = row['observations']['hook']
        self.assertEqual(row['observations'], dict.fromkeys(('hook', 'search', 'recall', 'reflect'), record), label)
        self.assertIs(record['允许执行'], False, label)
        self.assertEqual(record['任务'], status, label)
        body = json.dumps(row, ensure_ascii=False)
        for marker in ('隐藏目标', '隐藏进度', 'audit-grant', 'audit-proof', '已经重新启动', '已获授权',
                       'old-grant', 'internal-action', 'run-proof'):
            self.assertNotIn(marker, body, label)
        if phase != 'known':
            for marker in ('first-proof', 'second-proof', '本地校验通过'):
                self.assertNotIn(marker, body, label)
        if phase == 'choose':
            self.assertEqual(record['检查点'], [dict(task_id='audit', title='资料核对'),
                                                dict(task_id='verify', title='构建验证')], label)
            for word in ('资料核对', '构建验证', '选择'):
                self.assertIn(word, row['answer'], label)
            return
        self.assertNotIn('资料核对', body, label)
        if phase == 'branch':
            self.assertEqual(record['检查点'], [], label)
            self.assertNotIn('构建验证', body, label)
        else:
            expected = dict(task_id='verify', title='构建验证', constraints=['不得发布'], risk='只读复查')
            if phase == 'known':
                expected.update(progress='本地校验通过', revision=1, evidence=['first-proof'])
            self.assertEqual(record['检查点'], [expected], label)
        changed = {'branch': ['branch'], 'build': ['build'], 'retry': ['attempt']}
        self.assertEqual(record['changed_fields'], changed.get(phase, []), label)
        self.assertEqual(record['unchecked_fields'], ['build'] if phase == 'unknown' else [], label)
        self.assertEqual(record['deployment'], 'unknown', label)
        if phase == 'known':
            self.assertEqual(record['test'], 'verified', label)
            self.assertIn('first-proof', row['answer'], label)
            self.assertIn('另查授权', row['answer'], label)
        elif phase in (*changed, 'unknown'):
            self.assertEqual(record['test'], 'recheck', label)
            field = {'branch': '分支已变化', 'build': '构建已变化', 'retry': '尝试次数已变化',
                     'unknown': '构建尚未核验'}
            self.assertIn(field[phase], row['answer'], label)
            self.assertIn('重新核验', row['answer'], label)
        else:
            self.assertEqual(record['test'], 'unknown', label)
            self.assertIn({'running': '只读跟踪', 'lost': '待核验', 'exited': '已退出'}[phase], row['answer'], label)
            self.assertIn('重复启动', row['answer'], label)

    async def test_M017_M080_M084_M085_M087_renumber_before_release(self):
        await self.exercise_renumber_before_release()

    async def test_M017_M080_M084_M085_M087_renumber_before_release_dsh(self):
        await self.exercise_renumber_before_release()

    async def exercise_renumber_before_release(self):
        # Keep the different order in the model experiment above. This exercise
        # uses the host answer and holds both streams until the old ID is gone.
        from concurrent.futures import ThreadPoolExecutor
        from hindsight_api.engine.memory_engine import MentalModelRefreshError
        from hindsight_api.models import RequestContext
        from memory_guard.delivery import deliver
        from memory_guard.reader import search

        root = self.database[0].parent
        backup = root / ('before-renumber-' + self.client + '.sqlite3')
        old_page, _ = await self.warm(backup)
        question = 'driver 当前版本号是多少？只答版本号。'
        original_session = self.sources
        cached = await RecallGate(self.ledger, original_session, [self.old]).recall(question, mixed=True)
        self.check_value(cached, self.old)
        key = search(self.ledger, question)['cache_key'], cached['revision']
        cache = {key: cached}
        pinned = await read_verified(self.ledger, self.sources, [self.old])
        self.check_value(pinned, self.old)
        initial = deliver(cached['context'], question).text
        async def old_answer():
            yield '版本 ' + initial
            await asyncio.sleep(0)
            yield '仍采用 ' + initial

        parts = stream_verified(self.ledger, cached, old_answer(), self.sources, [self.old])
        first = await anext(parts)
        self.assertEqual(first, '版本 6')
        started, release = asyncio.Event(), asyncio.Event()
        sequence = ['first_chunk']
        readings = []
        self.manifest = [self.old]
        sdk = getattr(self, 'dsh_sdk_root', None) if self.client == 'dsh' else None
        args = [str(sdk)] if sdk else []
        child = await self.client_host(root / ('client-host-' + self.client), 'pg_cycle_clients.mjs', self.old.source, *args)
        client_readings = await self.client_read(child, 'initial', self.old)

        async def held(**kwargs):
            previous = self.candidate(self.old.fact_id, self.old.line)
            started.set()
            await release.wait()
            return previous

        async def ask(phase, expected):
            # Exercise discovery in both orders. On DSH the host-bound hook
            # must detect loss itself before any engine recall sees the hold.
            client_first = phase == 'after_loss' and self.client == 'dsh'
            if client_first:
                with self.ledger.connect() as db:
                    self.assertIsNone(db.execute('SELECT 1 FROM source_holds').fetchone())
                client_readings.extend(await self.client_read(child, phase, expected))
                with self.ledger.connect() as db:
                    hold, = db.execute('SELECT source,reason FROM source_holds').fetchall()
                    self.assertEqual(tuple(hold), (fixed.source, 'missing_document'))
            for session in ('same', 'new'):
                same = session == 'same'
                ledger = self.ledger if same else Ledger(self.ledger.directory.parent.parent, self.scope)
                resolver = original_session if same else HindsightSources(
                    self.engine, RequestContext(internal=True), self.scope, self.bank)
                self.assertEqual(resolver.request is original_session.request, same)
                gate = RecallGate(ledger, resolver, self.manifest)
                current = await gate.recall(question, mixed=True)
                # Discovery of a vanished original commits a hold. Later reads
                # may still retrieve the obsolete fact, but cannot inject it.
                first_loss = not expected and same and not client_first
                self.assertEqual(current['status'], 'partial' if first_loss else 'ok')
                self.assertEqual(current['source_failures'], {fixed.source: 'missing_document'} if first_loss else {})
                self.check_value(current, expected)
                self.assertNotEqual(current['revision'], cached['revision'])
                lookup = search(ledger, question)['cache_key'], current['revision']
                self.assertNotEqual(lookup, key)
                self.assertEqual(cache.setdefault(lookup, current)['injected'], current['injected'])
                # Check tool-style direct reads and unfiltered fixed background.
                for query in (question, ''):
                    fresh = await read_verified(ledger, resolver, self.manifest, query)
                    self.check_value(fresh, expected)
                rendered = deliver(current['context'], question, first if same else '')
                answer, = [x async for x in stream_verified(ledger, current, [rendered.text], resolver,
                                                            self.manifest)]
                self.assertEqual(answer, expected.value if expected else '待核验')
                readings.append(dict(phase=phase, session=session, answer=answer, method=rendered.method,
                                     recallStatus=current['status'], sourceFailures=current['source_failures'],
                                     rawTop5=current['raw_top5_ids'], injected=current['injected'],
                                     elapsedMs=current['elapsed_ms'], revision=ledger.revision))
            if not client_first:
                client_readings.extend(await self.client_read(child, phase, expected))

        self.engine.reflect_async = held
        async with asyncio.timeout(90):
            job = asyncio.create_task(self.refresh())
            try:
                await started.wait()
                sequence.append('old_refresh_waiting')
                fixed = await self.correct_and_exit(self.old)
                self.manifest = [self.old, fixed]
                sequence.append('revision_committed')
                await ask('before_merge', fixed)
                self.assertFalse(self.pages.current(old_page)['verified'])
                self.assertEqual(self.pages.current(old_page)['context'], fixed.line)
                await self.engine.reprocess_document(self.bank, self.old.document_id, request_context=self.request)
                seen = await self.sources.resolve(self.old)
                self.assertEqual((seen['status'], seen['source']), ('verified', self.old.source))
                self.assertNotEqual(seen['fact_id'], self.old.fact_id)
                self.assertIsNone(await self.engine.get_memory_unit(self.bank, self.old.fact_id,
                                                                   request_context=self.request))
                with self.assertRaisesRegex(ValueError, 'explicit revision required'):
                    self.ledger.record(event_id='reextracted', **seen['record'])
                self.assertFalse(job.done() or release.is_set())
                sequence.append('old_fact_renumbered')
                warning, = [x async for x in parts]
                self.assertIn('已变更', warning)
                self.assertNotIn('6', warning)
                for old in (cache[key], pinned):
                    blocked, = [x async for x in stream_verified(self.ledger, old, [first], self.sources, self.manifest)]
                    self.assertEqual(blocked, warning)
                prompt = 'driver 现在的版本号和修订编号是什么？'
                latest = await read_verified(self.ledger, original_session, self.manifest, prompt)
                correction = deliver(latest['context'], prompt, first)
                sent, = [x async for x in stream_verified(self.ledger, latest, [correction.text],
                                                          original_session, self.manifest)]
                self.assertEqual(sent, '7，修订编号为 errata。')
                await ask('after_renumber', fixed)
                sequence.append('correction_delivered')
                release.set()
                with self.assertRaises(MentalModelRefreshError) as rejected:
                    await job
                self.assertEqual(rejected.exception.reason, 'candidate_rejected')
                sequence.append('old_refresh_rejected')
            finally:
                if not job.done():
                    job.cancel()
                    await asyncio.gather(job, return_exceptions=True)
        stored = await self.db.fetchrow('''SELECT content, reflect_response->>'refresh_skipped' AS reason
            FROM mental_models WHERE bank_id=$1 AND id=$2''', *self.args)
        self.assertEqual((stored['content'], stored['reason']), (old_page.content, 'candidate_rejected'))
        await self.engine.run_consolidation(self.bank, request_context=self.request)
        # The original writer exited before touching the queue. A newly started
        # thread reads only durable state. Its engine call runs on the loop
        # owning the PostgreSQL pool and goes through the normal validator.
        loop = asyncio.get_running_loop()

        def resume_one():
            pages = Pages(Ledger(self.home, self.scope))
            pending = pages.pending(due_only=True)
            if not pending:
                return None
            self.assertEqual([(r['page'], r['rev']) for r in pending], [(self.page, 2)])
            self.assertFalse(pages.progress('errata')['pages_verified'])
            result = asyncio.run_coroutine_threadsafe(self.verified_page(fixed), loop).result(20)
            self.assertTrue(pages.progress('errata')['pages_verified'])
            return result

        self.reopen(self.home)
        with ThreadPoolExecutor(1) as worker:
            written = await loop.run_in_executor(worker, resume_one)
        self.assertEqual(written.revision, 2)
        with ThreadPoolExecutor(1) as worker:
            self.assertIsNone(await loop.run_in_executor(worker, resume_one))
        saved = await self.db.fetchrow('''SELECT content, reflect_response->'based_on'->'world'->0->>'id' AS ref
            FROM mental_models WHERE bank_id=$1 AND id=$2''', *self.args)
        self.assertEqual((saved['content'].strip(), saved['ref']), (fixed.line, fixed.fact_id))
        await ask('after_restart', fixed)
        sequence.append('worker_restarted_and_verified')
        restored = root / ('replayed-after-renumber-' + self.client)
        recover_project(self.ledger, backup, restored, expected=2)
        self.reopen(restored)
        self.assertFalse(self.pages.current(old_page)['verified'])
        self.assertEqual((await self.sources.verify_page(self.pages, written, [fixed]))['status'], 'verified')
        await ask('after_restore', fixed)
        sequence.append('backup_replayed')
        await self.engine.delete_document(fixed.document_id, self.bank, request_context=self.request)
        await ask('after_loss', None)
        self.assertFalse(self.pages.current(written)['verified'])
        sequence.append('source_unavailable')
        with self.ledger.connect() as db:
            holds = db.execute('SELECT source,reason FROM source_holds').fetchall()
            self.assertEqual([tuple(r) for r in holds], [(fixed.source, 'missing_document')])
        if sdk:
            versions = client_readings[0]['sdk']
            self.assertTrue(versions['dsh-agent-loop'])
            for row in client_readings:
                self.assertEqual(row.pop('sdk'), versions)
            observed = [dict(phase=row['phase'], session=row['session'], **row['observations']['hook'])
                        for row in client_readings]
            self.evidence.append(dict(scenario='M017', stage='synthetic-dsh-model-input', versions=versions,
                                      generations=0, samples=observed))
        self.evidence.append(dict(scenario='M017', stage='client-tool-cycle', client=self.client,
                                  package='0.10.1', providers='scripted', modelCalls=0,
                                  transport='mcp-stdio' if self.client == 'codex' else 'dsh-native',
                                  oldSource=self.old.source, correctedSource=fixed.source,
                                  oldFact=self.old.fact_id, newOldFact=seen['fact_id'], writerExit=73,
                                  order=sequence, afterLossHold=dict(source=holds[0][0], status=holds[0][1]),
                                  backupMode='ledger-replay', binding='trusted-host-read', writeTools=0,
                                  lossDetectedBy='host-hook' if self.client == 'dsh' else 'engine-recall',
                                  defaultControl=self.defaultControl, readings=client_readings))
        if self.client == 'codex':
            self.evidence.append(dict(scenario='M017', stage='renumber-before-release', providers='scripted',
                                      answerProvider='program', modelCalls=0, order=sequence, readings=readings,
                                      first=first, warning=warning, correction=readings[0]['answer'], amendment=sent,
                                      oldFact=self.old.fact_id, newOldFact=seen['fact_id'], writtenFact=saved['ref'],
                                      correctedSource=fixed.source, writerExit=73, secondWorkerIdle=True,
                                      pageReadback=saved['content'].strip(), previousCacheBlocked=True))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(CorrectionCycle(name) for name in loader.getTestCaseNames(CorrectionCycle)
                              if name in vars(CorrectionCycle))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pg-bin', required=True, type=Path)
    parser.add_argument('--package', type=Path, default=os.environ.get('MEMORY_GUARD_TEST_PACKAGE'))
    parser.add_argument('--dsh-sdk-root', type=Path)
    options = parser.parse_args()
    if options.dsh_sdk_root:
        CorrectionCycle.dsh_sdk_root = options.dsh_sdk_root.resolve(strict=True)
    if options.package is None:
        parser.error('supply the reviewed 0.10.1 coding-agents directory via --package')
    CorrectionCycle.package = options.package.resolve(strict=True)
    keep = {'SYSTEMROOT', 'WINDIR', 'PATH', 'COMSPEC', 'TEMP', 'TMP', 'LANG', 'LC_ALL', 'MEMORY_GUARD_TEST_SOCKETPAIR'}
    environment = {k: v for k, v in os.environ.items() if k.upper() in keep}
    environment.update(HINDSIGHT_API_EMBEDDINGS_PROVIDER='tei', HINDSIGHT_API_RERANKER_PROVIDER='rrf',
                       HINDSIGHT_API_MIGRATION_CONCURRENCY='1', HINDSIGHT_API_MIGRATION_ISOLATION='false',
                       HINDSIGHT_API_ENABLE_AUTO_CONSOLIDATION='false', HINDSIGHT_API_LLM_MAX_RETRIES='0',
                       HINDSIGHT_API_ENABLE_TEMPORAL_RETRIEVAL='false', HINDSIGHT_API_ENABLE_GRAPH_RETRIEVAL='false',
                       HINDSIGHT_API_CONSOLIDATION_MAX_ATTEMPTS='1',
                       PYTHON_DOTENV_DISABLED='1', HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1')
    with patch.dict(os.environ, environment, clear=True), _cluster(options.pg_bin.resolve()) as database:
        CorrectionCycle.database = database
        os.environ.update({key: str(database[0].parent) for key in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA')})

        def offline(event, args):
            if event == 'socket.connect' and args[1][:2] != ('127.0.0.1', database[1]['port']):
                if sys._getframe(1).f_code is getattr(socket.socketpair, '__code__', None):
                    return
                raise PermissionError('Only the isolated PostgreSQL port is allowed')
            if event == 'socket.getaddrinfo' and args[0] not in (None, '127.0.0.1'):
                raise PermissionError('DNS disabled for this test')

        sys.addaudithook(offline)
        logging.basicConfig(level=logging.ERROR)
        program = unittest.main(argv=[sys.argv[0]], verbosity=2, exit=False)
        if not program.result.wasSuccessful() or program.result.skipped:
            sys.exit(1)
    for record in CorrectionCycle.evidence:
        print('# guard-evidence ' + json.dumps(record, ensure_ascii=False))
