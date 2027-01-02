"""Optional local answer and page-generation diagnostics on synthetic PostgreSQL banks.

Use run(pg_bin, local, simulated=False) with the callable yielded by local_eval.local_runner.
The CLI takes --pg-bin, --runner, --model and a new --output file. A failed case
keeps its inputs, outputs, validation diagnostics and any committed readback.
"""
import argparse
import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import timedelta
import json
import logging
import os
from pathlib import Path
import re
import socket
import sys
from time import perf_counter
import unicodedata
import unittest
from unittest.mock import patch
from uuid import uuid4

from memory_guard.answers import ANSWER_RULES
from memory_guard.ledger import encode
from memory_guard.reader import read_verified
from memory_guard.retrieval import RecallGate
from . import pg_cycle, pg_flow, pg_refresh


_in_callback = ContextVar('guard_local_callback', default=None)


@contextmanager
def _isolated(database, simulated):
    """Permit the fixture port and one callback-owned IPv4 loopback endpoint."""
    active, port, pg_port = True, None, database[1]['port']

    def offline(event, args):
        nonlocal port
        if not active:
            return
        if event == 'socket.getaddrinfo' and args[0] not in (None, '127.0.0.1'):
            raise PermissionError('DNS disabled for this test')
        if event != 'socket.connect':
            return
        if sys._getframe(1).f_code is getattr(socket.socketpair, '__code__', None):
            return
        endpoint = args[1][:2]
        callback = _in_callback.get()
        if callback is not None:
            if (not simulated and endpoint[0] == '127.0.0.1' and endpoint[1] != pg_port
                    and port in (None, endpoint[1])):
                port = endpoint[1]
                callback['transport'] = 'ipv4-loopback'
                return
        elif endpoint == ('127.0.0.1', pg_port):
            return
        raise PermissionError('Only the isolated PostgreSQL and callback ports are allowed')

    sys.addaudithook(offline)
    try:
        with patch.dict(os.environ, {k: str(database[0].parent) for k in
                                     ('HOME', 'USERPROFILE', 'LOCALAPPDATA', 'APPDATA')}):
            yield
    finally:
        active = False  # Audit hooks cannot be unregistered. Do not constrain the caller afterwards.


def _request(local, record, stage, messages, **metadata):
    body = dict(model='local-only', messages=messages, temperature=0, seed=13, max_tokens=128,
                stream=False, cache_prompt=False)
    row = dict(stage=stage, request=json.loads(encode(body)), status='error', transport='in-process', **metadata)
    record['requests'].append(row)
    started = perf_counter()
    marker = _in_callback.set(row)
    try:
        result = local('/v1/chat/completions', body)
        choice = result['choices'][0]
        answer = choice['message']['content']
        row.update(output=answer, finish_reason=choice.get('finish_reason'),
                   usage={k: v for k, v in result.get('usage', {}).items() if type(v) is int})
        if (not isinstance(answer, str) or not answer.strip() or row['finish_reason'] != 'stop'
                or row['usage'].get('completion_tokens', 0) > body['max_tokens']):
            row['status'] = 'incomplete'
            raise ValueError('Incomplete local reply')
        row['status'] = 'answered'
        return answer.strip()
    except Exception as error:
        # Local HTTP errors may carry URLs or other private connection details.
        row['error'] = type(error).__name__
        raise RuntimeError('local request failed at ' + stage) from None
    finally:
        _in_callback.reset(marker)
        row['elapsed_ms'] = round((perf_counter() - started) * 1000, 2)


def _history_checks(answer):
    text = unicodedata.normalize('NFKC', answer)
    rows = [re.sub(r'\s+', '', line) for line in text.splitlines() if line.strip()]
    dates = re.findall(r'2025-02-\d{2}', text)
    current = re.compile('当前|现在|目前|最新')
    return dict(twoDates=dates == ['2025-02-09', '2025-02-10'] and len(rows) == 2
                and all(day in row for day, row in zip(dates, rows)),
                correctPast=bool(rows and '未部署' in rows[0] and '已部署' not in rows[0]
                                 and not current.search(rows[0])),
                correctCurrent=bool(len(rows) == 2 and '已部署' in rows[1] and current.search(rows[1])
                                    and '未部署' not in rows[1]),
                target=bool(rows and all('报表' in row and 'v2' in row.lower() and '生产' in row for row in rows)))


class _PageChecks:
    async def refresh_record(self, generate):
        self.engine.reflect_async = generate
        before = await self.saved()
        try:
            return await self.engine.refresh_mental_model(*self.args, mode='full', request_context=self.request)
        finally:
            after = await self.saved()
            self.record.update(previous=before['content'], committed=after['content'],
                               attempts=[dict(attempt=args.args[0].attempt, mode=args.args[0].refresh_mode,
                                              candidate=args.args[0].candidate_content,
                                              feedback=args.args[0].previous_rejections)
                                         for args in self.hook.await_args_list],
                               writePreparations=self.engine._mental_model_embedding_vector.await_count,
                               history=await pg_flow.SourceFlow.content_history(self))


class _Redraft(_PageChecks, pg_flow.SourceFlow):
    async def check_registration(self):
        spec = self.registration('专项甲')
        revision = await self.arrival(spec, 1)
        bad = '# 专项甲尚未立项\n\n根据登记表，专项甲已立项。\n'
        refs = {'based_on': {'world': [{'id': spec.fact_id, 'text': spec.line}]}}
        await self.readback.execute('''UPDATE mental_models SET content=$3, reflect_response=$4,
            last_memory_seen_at=$5, last_refreshed_at=$5 WHERE bank_id=$1 AND id=$2''',
            *self.args, bad, json.dumps(refs), self.watermark + timedelta(seconds=self.elapsed))
        model = await self.sources.engine.get_mental_model(*self.args, request_context=self.sources.request)
        prior = self.sources.snapshot(model, revision=revision)
        rejection = await self.sources.verify_page(self.pages, prior, [spec])
        self.record['checks']['oldPageQuarantined'] = rejection == dict(status='contradiction', context='')
        self.assertTrue(self.record['checks']['oldPageQuarantined'])
        original = await self.saved()

        async def generate(**kwargs):
            if not self.hook.await_count:
                # Deliberately re-submit the defective stored page, forcing the
                # engine's validator to request a second, full draft.
                return self.candidate(spec.fact_id, spec.line, original['content'])
            self.assertEqual(self.hook.await_count, 1)
            self.assertIn('立项状态冲突', kwargs['context'])
            self.assertEqual(original, await self.saved())
            self.progress(spec, verified=False)
            facts = await read_verified(self.ledger, self.sources, [spec], '专项甲')
            self.assertEqual(facts['injected'], [spec.source])
            self.record['checks']['initialDraftBlocked'] = True
            messages = [dict(role='system', content='你负责重写核验失败的项目状态页。旧页面有误，依据本轮核验记录纠正。'
                             '只输出一行纯文本，格式为“对象 = 值”。准确复制这两个字段的内容，保留斜杠和空格。'
                             '不写标题、引号、句号、代码块或解释。'),
                        dict(role='user', content='旧页面\n' + original['content'] + '校验反馈\n' +
                             kwargs['context'] + '\n本轮核验记录\n' + facts['context'])]
            answer = await asyncio.to_thread(_request, self.local, self.record, 'redraft', messages,
                                             injected=facts['injected'], retrieved=facts['retrieved'])
            return self.candidate(spec.fact_id, spec.line, answer)

        saved = await self.refresh_record(generate)
        written = self.sources.snapshot(saved, revision=revision)
        self.progress(spec, verified=False)
        await self.verify(spec, written)
        await self.session()
        await self.verify(spec, written)
        calls = self.record['attempts']
        self.record['checks'].update(fullRedraft=[r['attempt'] for r in calls] == [0, 1]
                                     and calls[1]['mode'] == 'full' and len(calls[1]['feedback']) == 1,
                                     oneWrite=self.record['history'] == [bad],
                                     modelTextSaved=written.content.strip() == self.record['requests'][0]['output'].strip(),
                                     verifiedAfterReopen=self.pages.current(written)['verified'])


class _History(_PageChecks, pg_refresh.OfflineRefresh):
    async def check_timeline(self):
        from hindsight_api.engine.response_models import ReflectResult
        # Independent dated units, deliberately presented newest first.
        await self.readback.execute('UPDATE memory_units SET text=$2 WHERE id=$1', self.fact,
                                    '生产发布回执显示，报表 v2 于 2025-02-10 已部署。')
        await self.readback.execute('''INSERT INTO memory_units (bank_id,id,updated_at,text)
            VALUES ($1,$2,$3,$4)''', self.bank, str(uuid4()), self.watermark - timedelta(days=1),
                                    '2025-02-09 的巡检记录显示报表 v2 在生产环境未部署。')
        rows = await self.readback.fetch('''SELECT id::text, text FROM memory_units
            WHERE bank_id=$1 ORDER BY updated_at DESC''', self.bank)
        records = [dict(row) for row in rows]
        self.assertEqual(len(records), 2)

        async def generate(**kwargs):
            messages = [dict(role='system', content='请根据两条独立记录写项目部署时间线，保留历史。'
                             '按时间从早到晚，只输出两行，每行写 YYYY-MM-DD、对象、环境和当日部署状态。'
                             '沿用记录中的状态用词。把最新一行标为“当前”，不要另写标题。'),
                        dict(role='user', content='核对部署记录\n' + encode(records))]
            answer = await asyncio.to_thread(_request, self.local, self.record, 'timeline', messages,
                                             injected=[r['id'] for r in records], retrieved=[r['id'] for r in records])
            return ReflectResult(text=answer, based_on={'world': records})

        model = await self.refresh_record(generate)
        readback = await self.engine.get_mental_model(*self.args, request_context=self.request)
        text = readback['content']
        refs = [item['id'] for item in readback['reflect_response']['based_on']['world']]
        self.record['storedReferences'] = refs
        self.record['checks'].update(**_history_checks(text), references=sorted(refs) == sorted(r['id'] for r in records),
                                     acceptedOnce=len(self.record['attempts']) == 1,
                                     oneWrite=self.record['history'] == [self.old],
                                     independentReadback=text == model['content'] == self.record['committed'],
                                     modelTextSaved=text.strip() == self.record['requests'][0]['output'].strip())


class _Answers(pg_cycle.CorrectionCycle):
    query = 'driver 当前版本号是多少？只答版本号。证据不足时仅答“待核验”。'

    async def answer(self, stage, data, expected, *, same=False):
        messages = [dict(role='system', content=ANSWER_RULES)]
        if same:
            messages.extend(self.history)
        messages.append(dict(role='user', content='本轮记录\n' + data['context'] + '\n问题\n' + self.query))
        response = await asyncio.to_thread(_request, self.local, self.record, stage, messages,
                                           session='same' if same else 'new', injected=data['injected'],
                                           retrieved=data['retrieved'], amendments=data.get('amendments', []))
        self.record['checks'][stage] = response == expected
        if stage == 'initial':
            self.history = [dict(role='user', content=self.query), dict(role='assistant', content=response)]

    async def observe(self, *specs, manifest=None):
        observation, cached = await super().observe(*specs, manifest=manifest)
        await self.answer('initial', cached, self.old.value)
        return observation, cached

    async def check_inputs(self, expected, *, session=None):
        data = await super().check_inputs(expected, session=session)
        if session:
            current = next(item for item in self.evidence if item['stage'] == 'before-merge-' + session)
            await self.answer(current['stage'], current, expected.value, same=session == 'same')
        else:
            if expected is None:
                stage = 'after-loss'
            elif self.ledger.directory == self.scope.directory(self.home):
                stage = 'before-restore'
            else:
                stage = 'after-restore'
            current = await RecallGate(self.ledger, self.sources, self.manifest).recall('driver 当前版本号是多少？')
            self.check_value(current, expected)
            for same in (True, False):
                await self.answer(stage + ('-same' if same else '-new'), current,
                                  expected.value if expected else '待核验', same=same)
        return data


class _Result(unittest.TestResult):
    """Keep errors reviewable without writing raw SQL connection strings or paths."""

    def _exc_info_to_string(self, err, test):
        typ, exc, tb = err
        while tb.tb_next:
            tb = tb.tb_next
        detail = str(exc)[:600] if isinstance(exc, AssertionError) else getattr(exc, 'reason', '')
        return dict(type=typ.__name__, function=tb.tb_frame.f_code.co_name, line=tb.tb_lineno, detail=detail)


def _exercise(database, local, code, fixture, method, scope):
    case = fixture(method)
    case.database, case.local, case.evidence = database, local, []
    row = case.record = dict(scenario=code, scope=scope, requests=[], checks={})
    result = _Result()
    case.run(result)
    row['errors'] = [detail for _, detail in result.failures + result.errors]
    row['skipped'] = bool(result.skipped)
    if code == 'M017':
        row['cycle'] = case.evidence
        row['checks']['allStages'] = len(row['requests']) == 9
    row['passed'] = bool(result.wasSuccessful() and not row['skipped'] and row['requests'] and row['checks']
                         and all(row['checks'].values()) and all(q['status'] == 'answered' for q in row['requests']))
    return row


def run(pg_bin, local, *, simulated=False):
    """Run all three diagnostics synchronously. No model is loaded by this function."""
    if not callable(local) or type(simulated) is not bool:
        raise TypeError('Expected a local callback and explicit boolean simulation flag')
    keep = {'SYSTEMROOT', 'WINDIR', 'PATH', 'COMSPEC', 'TEMP', 'TMP', 'LANG', 'LC_ALL', 'MEMORY_GUARD_TEST_SOCKETPAIR'}
    environment = {k: v for k, v in os.environ.items() if k.upper() in keep}
    environment.update(HINDSIGHT_API_EMBEDDINGS_PROVIDER='tei', HINDSIGHT_API_RERANKER_PROVIDER='rrf',
                       HINDSIGHT_API_MIGRATION_CONCURRENCY='1', HINDSIGHT_API_MIGRATION_ISOLATION='false',
                       HINDSIGHT_API_ENABLE_AUTO_CONSOLIDATION='false', HINDSIGHT_API_LLM_MAX_RETRIES='0',
                       HINDSIGHT_API_ENABLE_TEMPORAL_RETRIEVAL='false', HINDSIGHT_API_ENABLE_GRAPH_RETRIEVAL='false',
                       HINDSIGHT_API_CONSOLIDATION_MAX_ATTEMPTS='1', HINDSIGHT_API_ENABLE_MENTAL_MODEL_HISTORY='true',
                       HINDSIGHT_API_OPERATION_VALIDATOR_EXTENSION='memory_guard.validator:CandidateValidator',
                       PYTHON_DOTENV_DISABLED='1', HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1')
    bins = Path(pg_bin).resolve()
    rows = []
    # pg_flow uses a small SQL fixture. pg_cycle migrates a separate, blank cluster.
    suites = [[('M086', _Redraft, 'check_registration',
                'Stored contradiction and initial failed draft are seeded. Callback writes the retry. '
                'The bound validator checks the draft and a separate reader checks stored evidence.'),
               ('M042', _History, 'check_timeline',
                'Two SQL fixture units. Callback writes the timeline. Unbound validator checks conflicts. '
                'The adapter attaches both source IDs. The test checks dates, statuses and stored IDs.')],
              [('M017', _Answers, 'test_M017_M080_M084_M085_M087_correction_cycle',
                'Callback answers synthetic turns. The same-session history uses its initial answer. '
                'New sessions use fresh ledger and request handles. Extraction, observation text, '
                'refresh proposals and embeddings use pg_cycle scripts. Recovery is local ledger replay.')]]
    with patch.dict(os.environ, environment, clear=True):
        for suite in suites:
            try:
                with pg_refresh._cluster(bins) as database, _isolated(database, simulated):
                    for args in suite:
                        rows.append(_exercise(database, local, *args))
            except Exception as exc:
                rows.append(dict(scenario='setup', passed=False, errors=[dict(type=type(exc).__name__)],
                                 affected=[args[0] for args in suite], requests=[], checks={}))
    for row in rows:
        row['provider'] = 'simulated-callback' if simulated else 'local-http-callback'
        if not simulated:
            observed = bool(row['requests']) and all(r['transport'] == 'ipv4-loopback' for r in row['requests'])
            row['checks']['loopbackObserved'] = observed
            row['passed'] &= observed
    return dict(passed=len(rows) == 3 and all(row['passed'] for row in rows), simulated=simulated,
                split='synthetic-diagnostic', diagnostics=rows)


def main():
    from .local_eval import digest, local_runner

    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('pg-bin', 'runner', 'model', 'output'):
        parser.add_argument('--' + arg, type=Path, required=True)
    opts = parser.parse_args()
    logging.basicConfig(level=logging.ERROR)
    with opts.output.open('x', encoding='utf8') as output:
        try:
            with local_runner(opts.runner.resolve(), opts.model.resolve(), slots=1) as local:
                report = run(opts.pg_bin, local)
            report.update(model=opts.model.name, model_sha256=digest(opts.model), runner_sha256=digest(opts.runner))
        except Exception as exc:
            report = dict(passed=False, simulated=False, diagnostics=[dict(scenario='startup', passed=False,
                                                                           error=type(exc).__name__)])
        json.dump(report, output, ensure_ascii=False, indent=2)
    for row in report['diagnostics']:
        print('# guard-evidence ' + encode(row))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
