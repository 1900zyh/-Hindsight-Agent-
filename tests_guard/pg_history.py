"""Same-bank historical and current decisions with a stale observation.

Real retain, consolidation, mixed recall and original reads in one disposable
Hindsight 1.4.1 database. Scripted extraction, consolidation and vectors. The
answer is produced by the host, with no model call or semantic quality claim.
"""
from dataclasses import replace
from datetime import timedelta, timezone
import json
import re
import unittest
from unittest.mock import patch

from memory_guard import Claim, Ledger
from memory_guard.answers import timeline
from memory_guard.hindsight import SourceSpec
from memory_guard.ledger import instant
from memory_guard.reader import stream_verified
from memory_guard.verified_history import recall_decision
from . import pg_reprocess


ZONE = timezone(timedelta(hours=8))
CURRENT = '离线同步目前采用什么方案？只答方案名。'
PAST = '离线同步 6 月 2 日中午采用什么方案？只答方案名。'


def day(d):
    return instant(f'2026-06-{d:02}T00:00:00+08:00')


class History(pg_reprocess.Reprocess):
    evidence = []

    async def source(self, doc, value):
        line = self.claim.label() + ' = ' + value
        self.script.lines.append(line)
        meta = dict(client=self.scope.client, project=self.scope.project, revision=doc)
        [[key]] = await self.engine.retain_batch_async(self.bank,
            [dict(document_id=doc, content=line, metadata=meta)], request_context=self.request)
        return SourceSpec(self.scope, self.bank, self.claim, value, doc, doc, key, kind='decision')

    async def prepare(self):
        from hindsight_api.engine.response_models import LLMCallResult
        self.claim = Claim('离线同步', 'decision', branch='release')
        self.old = await self.source('record-a', '甲')

        async def observation(*, scope, messages, **kwargs):
            self.assertEqual(scope, 'consolidation')
            label, = re.findall(r'\[(F[0-9]+)\] ' + re.escape(self.old.line), messages[-1]['content'])
            fact = dict(fact_id=label, kind='lasting', about='sync', existing=[], new=[self.old.line],
                        adds='yes', same_as_fact=None)
            return LLMCallResult(content=dict(facts=[fact], deletes=[]))

        with patch.object(self.script, 'call', observation):
            await self.engine.run_consolidation(self.bank, request_context=self.request)
        self.new = await self.source('record-b', '乙')
        self.manifest = [self.old, self.new]
        items = await self.engine.list_memory_units(self.bank, fact_type='observation', state='valid',
                                                     request_context=self.request)
        entry, = items['items']
        self.observation = entry['id']
        original = await self.engine.get_memory_unit(self.bank, self.observation, request_context=self.request)
        self.assertEqual(original['source_memory_ids'], [self.old.fact_id])
        self.assertEqual(original['text'], self.old.line)
        self.assertIsNone(await self.db.fetchval('SELECT consolidated_at FROM memory_units WHERE bank_id=$1 AND id=$2',
                                                self.bank, self.new.fact_id))
        # The host first learns the change, then verifies the late, older record.
        # The upstream ingestion order remains independent of this receipt clock.
        self.home = self.ledger.directory.parent.parent
        for spec, effective, known, action in ((self.new, 3, 3, 'change'), (self.old, 1, 5, 'fact')):
            db = Ledger(self.home, self.scope, clock=lambda: day(known))
            pinned = await self.sources.resolve(spec)
            self.assertEqual(pinned['status'], 'verified')
            db.record(event_id=spec.document_id, effective=day(effective), action=action,
                      expected=db.revision, **pinned['record'])
        self.ledger = Ledger(self.home, self.scope, clock=lambda: day(6))

    async def ask(self, past=False, *, branch='release', manifest=None, **options):
        return await recall_decision(self.ledger, self.sources, self.manifest if manifest is None else manifest,
                                     PAST if past else CURRENT, self.claim, branch=branch, zone=ZONE,
                                     when='6 月 2 日中午' if past else None, **options)

    async def test_M006_M088_M089_same_bank_stale_observation(self):
        await self.prepare()
        answers = []
        for past, expected, other in ((False, self.new, self.old), (True, self.old, self.new)):
            # The public local-only path cannot approve these online originals.
            direct = timeline(self.ledger, [(self.claim, '6月2日中午' if past else None, None)], zone=ZONE)
            self.assertFalse(direct['injected'])
            result = await self.ask(past)
            self.assertCountEqual(result['raw_top5_ids'], [self.old.fact_id, self.observation, self.new.fact_id])
            self.assertEqual((result['answer'], result['stage'], result['method']), (expected.value, 'answered', 'record'))
            self.assertEqual(result['injected'], [expected.source])
            self.assertIn(expected.source, result['context'])
            self.assertNotIn(other.source, result['context'])
            self.assertNotIn(other.value, result['context'])
            self.assertEqual(result['failures'], [])
            point = json.loads(result['context'])
            self.assertEqual(point['口径'], '按现有证据回看' if past else '当前')
            if past:
                self.assertCountEqual(result['lineage'][expected.source], [self.observation, self.old.fact_id])
                self.assertIn('2026-06-05', point['入库'])
            else:
                self.assertEqual(result['lineage'][expected.source], [self.new.fact_id])
            answers.append(dict(query=PAST if past else CURRENT, expected=expected.value, **result))
        self.assertEqual(answers[0]['revision'], answers[1]['revision'])
        old_only = await self.ask(observations_only=True)
        self.assertEqual(old_only['raw_top5_ids'], [self.observation])
        self.assertEqual((old_only['stage'], old_only['answer']), ('not_retrieved', '待核验'))
        self.assertFalse(old_only['injected'])
        then = await self.ask(True, cutoff='当时')
        self.assertEqual((then['stage'], then['answer']), ('unverified', '待核验'))
        self.assertNotIn(self.old.source, then['context'])
        self.evidence.append(dict(scenario='M088', engine='Hindsight 1.4.1', providers='scripted',
                                  answerProvider='program', modelCalls=0, sameBank=True, branch=self.claim.branch,
                                  maxTokens=2000, clock='host receipt time', oldFact=self.old.fact_id,
                                  oldObservation=self.observation, newFact=self.new.fact_id,
                                  answers=answers, observationOnly=old_only, knownThen=then))

    async def test_M012_M088_no_retrospective_delivery_after_withdrawal(self):
        await self.prepare()
        self.ledger.record(self.claim, source='recall', kind='user', event_id='recall',
                           action='withdraw', expected=self.ledger.revision)
        with patch.object(self.sources, 'resolve', side_effect=AssertionError('withdrawn source lookup')) as get:
            for options in ({}, {'cutoff': '当时'}, {'observations_only': True}):
                result = await self.ask(True, **options)
                self.assertEqual(result['stage'], 'withdrawn')
                self.assertEqual(result['injected'], [])
                self.assertNotRegex(result['context'] + result['answer'], '甲|乙')
            get.assert_not_called()
        self.evidence.append(dict(scenario='M012', blockedHistory=True, originalLookups=0, injected=[]))

    async def test_M081_M088_recheck_original_and_revision(self):
        await self.prepare()
        with self.assertRaises(ValueError):
            await self.ask(branch='other')
        with self.assertRaises(ValueError):
            await self.ask(manifest=[replace(self.new, bank_id='other')])
        wrong = await self.ask(manifest=[replace(self.new, revision='wrong')])
        self.assertEqual((wrong['answer'], wrong['injected']), ('待核验', []))
        snapshot = await self.ask()
        resolve = self.sources.resolve

        async def invalidate(spec, **kwargs):
            self.assertEqual(spec, self.new)
            if 'reference' in kwargs:
                # Let the initially retrieved unit pass. Invalidate immediately
                # before the fresh original check at delivery.
                return await resolve(spec, **kwargs)
            removed = await self.engine.invalidate_memory_units(self.bank, [spec.fact_id], reason='fixture',
                                                                request_context=self.request)
            self.assertEqual(removed[0].status, 'invalidated')
            return await resolve(spec, **kwargs)

        with patch.object(self.sources, 'resolve', invalidate):
            missing = await self.ask()
        self.assertEqual((missing['stage'], missing['answer'], missing['injected']), ('not_injected', '待核验', []))
        self.assertIn('invalidated', missing['failures'])
        self.assertNotIn('甲', missing['context'])
        chunks = stream_verified(self.ledger, snapshot, [snapshot['answer']], self.sources, self.manifest)
        warning, = [chunk async for chunk in chunks]
        self.assertIn('核验', warning)
        self.assertNotIn('乙', warning)

        async def withdraw(spec, **kwargs):
            checked = await resolve(spec, **kwargs)
            self.ledger.record(self.claim, source=spec.source, kind='user', event_id='withdrawn', action='remove_source')
            return checked

        with patch.object(self.sources, 'resolve', withdraw), self.assertRaisesRegex(RuntimeError, 'revision changed'):
            await self.ask(True)
        self.assertEqual((await self.ask(True))['injected'], [])
        self.evidence.append(dict(scenario='M081', wrongBankBlocked=True, wrongBranchBlocked=True,
                                  wrongRevision=wrong, lostSource=missing, staleStreamBlocked=True,
                                  changedDuringLookupBlocked=True))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(History(name) for name in loader.getTestCaseNames(History)
                              if name in vars(History))


if __name__ == '__main__':
    from .pg_fixture import run_isolated
    run_isolated(History, __doc__)
