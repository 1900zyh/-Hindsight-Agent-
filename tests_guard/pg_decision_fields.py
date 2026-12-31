"""Read distinct route and linked decisions in two banks of one disposable engine.

The local engine runs real retain and mixed recall with scripted vectors and
extraction. The reviewed host supplies aliases and links. No generation calls.
"""
import os
from dataclasses import replace
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

from memory_guard import Claim, Ledger, Scope
from memory_guard.hindsight import HindsightSources, SourceSpec
from memory_guard.host_reader import BranchLabelBinding, VerifiedHostReader
from memory_guard.reader import read_verified
from . import pg_cycle, pg_history, pg_reprocess


ROUTE = '展馆接驳路线现在走哪条线？只答路线名。'
ALIAS = '导览牌上的参观班车路线目前走哪儿？只填所问内容。'
LINKED = '与当前版画装裱配套的底板厚度是多少？只答数值和单位。'
ADJACENT = '参观班车路线几点发车？只答所问单值，依据不足只写待核验。'
VALUES = {'codex': ('竹影线', '丝绸', '8毫米'), 'dsh': ('石桥线', '亚麻', '5毫米')}


class DecisionFields(pg_reprocess.Reprocess):
    evidence = []
    package = None
    source = pg_history.History.source
    client_host = pg_cycle.CorrectionCycle.client_host
    read_host_surfaces = pg_cycle.CorrectionCycle.read_host_surfaces

    async def test_M064_M081_M088_partial_original_and_registration_revocation(self):
        query = '西库的包装方案叫什么？'
        claim = Claim('包装', 'decision', branch='west')
        for client, value in [('codex', '纸封'), ('dsh', '布袋')]:
            bank = str(uuid4())
            scope = Scope(client, bank)
            root = self.database[0].parent / 'guard'
            ledger = Ledger(root, scope, create=True)
            sources = HindsightSources(self.engine, self.request, scope, bank,
                                       bank_generation=self.generation_reader(bank))
            specs = []
            for index, doc in enumerate(('receipt', 'duplicate'), 1):
                line = f'{doc} {claim.label()} = {value}'
                self.script.lines.append(line)
                meta = dict(client=client, project=bank, revision=doc)
                [[key]] = await self.engine.retain_batch_async(bank, [dict(document_id=doc, content=line,
                    metadata=meta)], request_context=self.request)
                spec = SourceSpec(scope, bank, claim, value, doc, doc, key, kind='decision', fragment=line)
                original = await sources.resolve(spec)
                self.assertEqual(original['status'], 'verified')
                ledger.record(event_id=doc, effective=index, **original['record'])
                specs.append(spec)
            binding = BranchLabelBinding(scope, bank, 'west', ('西库',), 'registry', 1, ledger.clock() + 120)
            live = binding

            def channel():
                return VerifiedHostReader(Ledger(root, scope), sources, specs, branch='west',
                                          branch_label_lookup=lambda: live)

            async def invalidate(spec):
                changed, = await self.engine.invalidate_memory_units(bank, [spec.fact_id], reason='fixture',
                                                                      request_context=self.request)
                self.assertEqual(changed.status, 'invalidated')

            await invalidate(specs[1])
            host = channel()
            old = await host.request(client, bank, 'context', query, 'west')
            self.assertEqual(old['answer'], value)
            self.assertIn(specs[0].source, old['context'])
            self.assertNotIn(specs[1].source, old['context'])
            live = replace(binding, revision=2)
            with self.assertRaises(PermissionError):
                await host.request(client, bank, 'revision', branch='west')
            live = binding
            with self.assertRaises(PermissionError):
                await host.request(client, bank, 'context', query, 'west')
            live = replace(binding, revision=2)
            restored = channel()
            fresh = await restored.read_decision(query)
            self.assertEqual((fresh['answer'], fresh['injected']), (value, [specs[0].source]))
            await restored.request(client, bank, 'context', query, 'west')
            await invalidate(specs[0])
            with self.assertRaises(RuntimeError):
                await restored.request(client, bank, 'revision', branch='west')
            missing = await channel().read_decision(query)
            self.assertFalse(missing['injected'])
            self.assertIn('待核验', missing['answer'])
            self.assertNotIn(value, missing['context'])
            self.evidence.append(dict(scenario='M081', stage='partial-original', client=client,
                                      survivor=True, oldChannelRejected=True, lastSourceLossBlocked=True))

    async def seed(self, client):
        if client == 'dsh':
            self.client, self.bank = client, str(uuid4())
            self.scope = Scope(client, self.bank)
            self.ledger = Ledger(self.database[0].parent / 'guard', self.scope, create=True)
            self.sources = HindsightSources(self.engine, self.request, self.scope, self.bank)
        route, frame, board = VALUES[client]
        specs = {}
        for uid, subject, value, options in (
                ('route', '展馆接驳路线', route, dict(aliases=['参观班车路线', '内部简称'])),
                ('board', '版画背板', board, dict(aliases=['底板厚度'])),
                ('frame', '版画装裱', frame, dict(links=[Claim('版画背板', 'decision')]))):
            self.claim = Claim(subject, 'decision')
            spec = specs[uid] = await self.source(uid, value)
            original = await self.sources.resolve(spec)
            self.assertEqual(original['status'], 'verified')
            self.ledger.record(event_id=uid, **original['record'], **options)
        return self.ledger, self.sources, specs

    async def invalidate(self, reader, query, key):
        preview = await reader.request(self.client, self.bank, 'context', query)
        spec = self.specs[key]
        self.assertEqual(preview['answer'], spec.value)
        changed, = await self.engine.invalidate_memory_units(
            self.bank, [spec.fact_id], reason='fixture', request_context=self.request)
        self.assertEqual(changed.status, 'invalidated')
        with self.assertRaisesRegex(RuntimeError, 'before delivery'):
            await reader.request(self.client, self.bank, 'revision')
        # Confirm permanent loss before comparing the two sessions' revisions.
        checked = await read_verified(self.ledger, self.sources, self.specs.values())
        self.assertEqual(checked['source_failures'][spec.source], 'invalidated')
        self.assertNotIn(spec.source, checked['injected'])

    def check_reading(self, reading, phase, other):
        surfaces = reading['observations']
        self.assertEqual(set(surfaces), {'hook', 'search', 'recall', 'reflect'})
        points = surfaces['hook']
        self.assertEqual(surfaces, dict.fromkeys(surfaces, points))
        expected = {'route': 'route', 'alias': 'route', 'linked': 'board'}.get(phase)
        self.assertEqual(reading['answer'], self.specs[expected].value if expected else '待核验')
        for spec in other.values():
            self.assertNotIn(spec.value, str(reading))
            self.assertNotIn(spec.source, str(reading))
        missing = {'lost-link': ('board',), 'lost-route': ('board', 'route')}.get(phase, ())
        for key in missing:
            spec = self.specs[key]
            self.assertNotIn(spec.value, str(reading))
            self.assertNotIn(spec.source, str(reading))
        current = {key: dict(对象=spec.claim.label(), 状态='已核验', 值=spec.value,
                             修订=key, 依据=[spec.source]) if key not in missing else
                   dict(对象=spec.claim.label(), 状态='待核验', 说明='暂无可核验的同范围依据，请勿引用旧结论。')
                   for key, spec in self.specs.items()}
        self.assertEqual(len(reading['background']), 2 if reading['startClear'] else 1)
        for background in reading['background']:
            self.assertCountEqual(background, list(current.values()))
        if phase in ('route', 'alias'):
            route = current['route']
            if phase == 'alias':
                route['匹配别名'] = ['参观班车路线']
            self.assertEqual(points, [route])
        elif phase == 'linked':
            parent, target = current['frame'], current['board']
            target['匹配别名'] = ['底板厚度']
            parent['直接关联'] = {k: target[k] for k in ('对象', '依据', '修订')}
            self.assertCountEqual(points, [parent, target])
        elif phase == 'lost-link':
            self.assertCountEqual(points, [current['frame'], current['board']])
        elif phase == 'lost-route':
            self.assertEqual(points, [])
        elif phase == 'adjacent':
            self.assertEqual(points, [current['route']])

    async def test_M011_M075_M081_scoped_route_and_link(self):
        sides = {client: await self.seed(client) for client in ('codex', 'dsh')}
        self.assertNotEqual(sides['codex'][1].bank, sides['dsh'][1].bank)
        before = self.script.calls.copy()
        for client, (ledger, sources, specs) in sides.items():
            self.client, self.bank = client, sources.bank
            self.scope, self.ledger, self.sources, self.specs = ledger.scope, ledger, sources, specs
            other = sides['dsh' if client == 'codex' else 'codex'][2]
            with self.assertRaises(ValueError):
                VerifiedHostReader(ledger, sources, [*specs.values(), other['route']])
            sources.bank_generation = self.generation_reader(sources.bank)
            reader = VerifiedHostReader(ledger, sources, specs.values(), allow_mixed_recall=lambda q: True)
            child = await self.client_host(self.database[0].parent / ('field-host-' + client),
                                           'pg_decision_fields.mjs')
            readings = []
            for phase, query in (('route', ROUTE), ('alias', ALIAS), ('linked', LINKED), ('adjacent', ADJACENT),
                                 ('lost-link', LINKED), ('lost-route', ALIAS)):
                if phase.startswith('lost-'):
                    await self.invalidate(reader, query, 'route' if phase == 'lost-route' else 'board')
                for session in ('same', 'new'):
                    with patch.object(self.engine, 'recall_async', wraps=self.engine.recall_async) as recall:
                        row = await self.read_host_surfaces(reader, child, phase, session, query)
                    self.assertEqual(recall.await_count, 4)
                    for call in recall.await_args_list:
                        self.assertEqual(call.args, (self.bank, query))
                        self.assertIs(call.kwargs['request_context'], sources.request)
                        self.assertEqual(call.kwargs['fact_type'], ['world', 'experience', 'observation'])
                    self.check_reading(row, phase, other)
                    readings.append(row)
            self.assertEqual(self.script.calls, before)
            self.evidence.append(dict(scenario='M011', stage='decision-fields', client=client, bank=self.bank,
                package='0.10.1', binding='trusted-host-read', modelCalls=0, writeTools=0,
                transport='mcp-stdio' if client == 'codex' else 'dsh-native', readings=readings))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(DecisionFields(name) for name in loader.getTestCaseNames(DecisionFields)
                              if name in vars(DecisionFields))


if __name__ == '__main__':
    from .pg_fixture import run_isolated
    if package := os.environ.get('MEMORY_GUARD_TEST_PACKAGE'):
        DecisionFields.package = Path(package).resolve(strict=True)
    run_isolated(DecisionFields, __doc__)
