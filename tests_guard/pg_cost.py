"""Exercise both PDF refresh policies against isolated Hindsight 1.4.1 page writes.

Run with the API Python: python -B -m tests_guard.pg_cost --pg-bin <directory>.
The clock is virtual for scheduling. The provider and token receipts are scripted.
"""
import asyncio
from dataclasses import replace
from datetime import timedelta
import json
import os
from time import perf_counter
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from memory_guard import Claim
from memory_guard.ledger import encode
from memory_guard.maintenance import Maintenance
from memory_guard.reader import read_verified
from . import pg_fixture, pg_flow
from .local_cost import EVENTS, QUERY, SUMMARY, _first_messages, _generate, summarize


def _provider(endpoint, body):
    if endpoint != '/v1/chat/completions' or body['cache_prompt']:
        raise ValueError('unexpected scripted request')
    messages = body['messages']
    if len(messages) == 2:
        row = json.loads(messages[1]['content'])
        text = row['对象'] + ' = ' + row['值']
        prompt, output = 10, 2
    else:
        records = [json.loads(line) for line in messages[-1]['content'].splitlines() if line.startswith('{')]
        row, = (r for r in records if r.get('对象') == 'driver / version')
        text = row.get('值', '待核验')
        prompt, output = 20, 1
    return dict(choices=[dict(finish_reason='stop', message=dict(content=text))],
                usage=dict(prompt_tokens=prompt, completion_tokens=output, total_tokens=prompt + output))


class RefreshPolicies(unittest.IsolatedAsyncioTestCase):
    database = None
    evidence = []

    async def make_side(self, name):
        import asyncpg

        data, settings = self.database
        admin = await asyncpg.connect(**settings)
        try:
            self.assertTrue(data.samefile(await admin.fetchval('SHOW data_directory')))
            # Name comes only from the frozen AB/BA fixture below.
            await admin.execute('CREATE DATABASE "' + name + '" TEMPLATE template0')
        finally:
            await admin.close()
        side = pg_flow.SourceFlow()
        side.database = data, dict(settings, database=name)
        side.enterContext = self.enterContext
        side.addAsyncCleanup = self.addAsyncCleanup
        await side.asyncSetUp()
        self.assertEqual(await side.readback.fetchval('SELECT current_database()'), name)
        self.assertEqual(await side.readback.fetchval('SELECT count(*) FROM banks'), 1)
        return side

    async def compare_arm(self, side, batch, arm):
        from hindsight_api.engine.response_models import ReflectResult
        from memory_guard.hindsight import SourceSpec

        row = dict(batch=batch, arm=arm, bank=side.bank, database=side.database[1]['database'],
                   events=[], requests=[], first_correct=False, passed=False)
        claim = Claim('driver', 'version')
        side.pages.register(side.page, [claim])
        worker = Maintenance(side.ledger, daily_limit=4096, per_refresh=1024)
        loop = asyncio.get_running_loop()
        specs = {}

        def prepare(draft, maximum, key):
            references = [specs[source] for source in draft.references]
            self.assertEqual(len({spec.value for spec in references}), 1)
            record = {'对象': claim.label(), '值': references[0].value, '依据': draft.references}
            text, tokens = _generate(_provider, row['requests'], 'refresh',
                                     [dict(role='system', content=SUMMARY),
                                      dict(role='user', content=encode(record))], perf_counter)
            return replace(draft, content=text), tokens

        async def publish(candidate):
            references = {specs[source].fact_id: specs[source] for source in candidate.references}
            origins = [{'id': fact_id, 'text': spec.line} for fact_id, spec in references.items()]
            side.engine.reflect_async = AsyncMock(return_value=ReflectResult(
                text=candidate.content, based_on={'world': origins}))
            model = await side.refresh()
            side.engine.reflect_async.assert_awaited_once()
            written = side.sources.snapshot(model, revision=candidate.revision)
            # The read-only engine pool is separate from the refresh engine's pool.
            observed = await side.sources.engine.get_mental_model(
                side.bank, side.page, detail='full', request_context=side.sources.request)
            readback = side.sources.snapshot(observed, revision=candidate.revision)
            self.assertEqual(written, readback)
            self.assertEqual(set(readback.references), set(references))
            # Recheck these actual SQL references against the source documents.
            for fact_id in readback.references:
                found = await side.sources.resolve(references[fact_id])
                self.assertEqual((found['status'], found['fact_id']), ('verified', fact_id))
            return tuple(replace(snapshot, references=tuple(sorted(
                references[ref].source for ref in snapshot.references))) for snapshot in (written, readback))

        def commit(candidate, key):
            # Maintenance holds its local write lock. The engine and independent
            # pool run on the fixture loop without re-entering that write lock.
            async def bounded_publish():
                async with asyncio.timeout(10):
                    return await publish(candidate)
            return asyncio.run_coroutine_threadsafe(bounded_publish(), loop).result()

        async def dispatch():
            return await asyncio.to_thread(worker.step, name='Progress', prepare=prepare, commit=commit)

        delay = 0 if arm == 'A' else 5
        for at, action, value in EVENTS:
            spec = SourceSpec(side.scope, side.bank, claim, value, f'doc-{at}', str(at), str(uuid4()))
            specs[spec.source] = spec
            side.elapsed = at
            mark = side.watermark + timedelta(seconds=at)
            metadata = dict(client=side.scope.client, project=side.scope.project, revision=spec.revision)
            async with side.readback.transaction():
                await side.readback.execute('''INSERT INTO documents(bank_id,id,original_text,retain_params)
                    VALUES ($1,$2,$3,$4)''', side.bank, spec.document_id, spec.line,
                                            encode({'metadata': metadata}))
                await side.readback.execute('''INSERT INTO memory_units(bank_id,id,updated_at,text,document_id)
                    VALUES ($1,$2,$3,$4,$5)''', side.bank, spec.fact_id, mark, spec.line, spec.document_id)
            source = await side.sources.resolve(spec)
            self.assertEqual(source['status'], 'verified')
            revision = side.ledger.record(event_id=spec.document_id, expected=side.ledger.revision,
                                          action=action, delay=delay, **source['record'])
            started = perf_counter()
            event = dict(at=at, revision=revision, state='pending', sync_ms=None, sql_step_wall_ms=None)
            row['events'].append(event)
            job, = side.pages.pending()
            due = int(job['due'] - side.watermark.timestamp())
            event['due'] = due
            self.assertEqual(due, at + (delay if action == 'fact' else 0))
            if action == 'correct':
                self.assertTrue(side.pages.progress(spec.document_id)['old_disabled'])
                before = await side.saved()
                previous = claim.label() + ' = ' + EVENTS[0][2] if arm == 'A' else side.old
                self.assertEqual(before['content'].strip(), previous)
                view = await read_verified(side.ledger, side.sources, specs.values(), QUERY)
                row.update(retrieved=view['retrieved'], injected=view['injected'])
                self.assertEqual(view['injected'], [spec.source])
                answer, _ = _generate(_provider, row['requests'], 'first',
                                      _first_messages(view['context']), perf_counter)
                row.update(first_answer=answer, first_ms=round((perf_counter() - started) * 1000, 3),
                           first_correct=answer == value)
                self.assertEqual(answer, value)
                self.assertEqual(await side.saved(), before)
            if due > at:
                before = await side.saved()
                self.assertEqual(await dispatch(), 'idle')
                self.assertEqual(await side.saved(), before)
                if at == 0:
                    continue
                side.elapsed = due - 0.001
                self.assertEqual(await dispatch(), 'idle')
                side.elapsed = due
            step = perf_counter()
            event['state'] = await dispatch()
            self.assertEqual(event['state'], 'verified')
            readback = await side.saved()  # Separate SQL connection from both engine pools.
            event['sql_step_wall_ms'] = round((perf_counter() - step) * 1000, 3)
            self.assertEqual(readback['last_memory_seen_at'], mark)
            self.assertEqual(readback['content'].strip(), spec.line)
            self.assertIsNone(readback['last_refresh_failed_at'])
            refs = json.loads(readback['reflect_response'])['based_on']['world']
            self.assertEqual({ref['id'] for ref in refs}, {s.fact_id for s in specs.values() if s.value == value})
            event.update(virtual_wait_ms=(due - at) * 1000,
                         sync_ms=round((due - at) * 1000 + (perf_counter() - started) * 1000, 3),
                         readback=dict(content=readback['content'].strip(), references=sorted(r['id'] for r in refs)))

        if arm == 'B':
            with side.ledger.connect() as connection:
                row['events'][0]['state'] = connection.execute('SELECT state FROM jobs WHERE rev=1').fetchone()[0]
        self.assertEqual([e['state'] for e in row['events']],
                         ['verified' if arm == 'A' else 'superseded', 'verified', 'verified'])
        row.update(maintenance=worker.usage(), persisted_writes=len(await side.content_history()),
                   pending=len(side.pages.pending()), passed=True)
        self.assertEqual(row['pending'], 0)
        self.assertEqual(row['persisted_writes'], 3 if arm == 'A' else 2)
        self.assertEqual(row['maintenance']['charged'], row['persisted_writes'] * 12)
        self.assertEqual(side.hook.await_count, row['persisted_writes'])
        return row

    async def test_refresh_policies_ab_ba(self):
        if not self.database:
            self.skipTest('Run with --pg-bin <directory>')
        # The fixture creates a minimal schema and bypasses server startup.
        with patch.dict(os.environ, dict(HINDSIGHT_API_OPERATION_VALIDATOR_EXTENSION=
                                        'memory_guard.validator:CandidateValidator',
                                        HINDSIGHT_API_ENABLE_MENTAL_MODEL_HISTORY='true')):
            rows = []
            for batch in ('AB', 'BA'):
                for arm in batch:
                    side = await self.make_side(f'cost_{batch.lower()}_{arm.lower()}')
                    rows.append(await self.compare_arm(side, batch, arm))
        self.assertEqual(len({row['bank'] for row in rows}), 4)
        metrics = {arm: summarize([r for r in rows if r['arm'] == arm]) for arm in 'AB'}
        self.assertEqual([metrics[a]['first']['numerator'] for a in 'AB'], [2, 2])
        self.assertEqual([metrics[a]['refresh_calls'] for a in 'AB'], [6, 4])
        self.assertEqual([metrics[a]['tokens_per_correct'] for a in 'AB'], [57, 45])
        self.assertEqual(metrics['A']['unsynced'], [])
        self.assertEqual([r['state'] for r in metrics['B']['unsynced']], ['superseded', 'superseded'])
        self.evidence.append(dict(scenario='PDF-refresh-ABBA', engine='1.4.1', provider='scripted',
            actual_model_calls=0, iid=False, scope='Four databases in one isolated PostgreSQL cluster. Scripted refresh '
                'and answer text, with fictional token receipts. No cache or real cost comparison. '
                'Virtual queue wait plus measured processing time reported separately from SQL-step wall time. '
                'Page revision comes from the guard ledger. Content, timestamp and references come from PostgreSQL.',
            schedule=EVENTS, trials=rows, summary=metrics))


if __name__ == '__main__':
    pg_fixture.run_isolated(RefreshPolicies, __doc__)
