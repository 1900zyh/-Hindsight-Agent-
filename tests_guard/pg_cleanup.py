"""M099. Remediate existing full embedding traces in a disposable single-bank copy."""
from dataclasses import asdict, replace
import json
import unittest

from memory_guard.erasure import LocalCopies
from memory_guard.erasure_status import local_progress
from memory_guard.erase_project import erase_project
from memory_guard.ledger import fingerprint
from memory_guard.privacy import PrivacyStore
from memory_guard.trace_cleanup import apply_review, review_traces
from memory_guard.turns import turn_key
from . import pg_erasure


class TraceExercise(pg_erasure.OnlineErasure):
    evidence = []
    expected_exclusions = 7  # Original, page and five linked local projections.

    async def retain(self, name, value):
        with PrivacyStore(self.ledger.directory.parent / 'privacy.sqlite3', self.scope.client) as privacy:
            turn = turn_key(self.scope.project, name)
            self.assertEqual(privacy.guard(turn, value), value)
            return await super().retain(name, value, turn_ref=privacy.turn_ref(turn))

    async def traces(self):
        return {r['id']: json.loads(r['body']) for r in await self.db.fetch(
            'SELECT id,to_jsonb(r)::text AS body FROM public.llm_requests r')}

    async def observe(self, *specs, **kwargs):
        await self.engine._llm_recorder.flush()
        before = await self.traces()
        result = await super().observe(*specs, **kwargs)
        if len(specs) == 2:
            # This is the only writer in a fresh cluster. Record the IDs of the
            # two calls that process both parents, never claim all unassigned rows.
            await self.engine._llm_recorder.flush()
            after = await self.traces()
            self.combined = {k for k in after.keys() - before.keys()
                             if after[k]['bank_id'] is None and all(
                                 any(s.line in t for t in after[k]['input']['texts']) for s in specs)}
            self.assertEqual(len(self.combined), 2)
        return result

    async def before_removal(self, authority, target, keep):
        self.auth, self.target, self.keep = authority, target, keep
        home = self.database[0].parent
        self.files = LocalCopies.create(home / 'copies', authority, self.scope.project, backup_days=14)
        self.layers = ('original', 'facts', 'observations', 'pages', 'index', 'cache')
        for spec in (target, keep):
            self.assertTrue(self.files.put('original', spec.document_id, spec.line))
            for layer in self.layers[1:]:
                self.assertTrue(self.files.put(layer, layer + spec.document_id, spec.line, sources=[spec.document_id]))
        self.files.backup()
        rows = await self.traces()
        self.named = {k for k, r in rows.items() if r['bank_id'] == self.bank and
                      (r['metadata'].get('document_id') == target.document_id or
                       r['operation'] in ('mental_model_write', 'refresh_mental_model')
                       and any(t.startswith(target.document_id + ' ') for t in r['input']['texts']))}
        self.assertEqual(len(self.named), 4)
        keys = self.named | self.combined
        args = self.db, target, authority, target.document_id
        with self.assertRaisesRegex(ValueError, 'provenance'):
            await review_traces(*args, keys, ledger=self.ledger)
        self.review = await review_traces(*args, keys, ledger=self.ledger, unassigned=self.combined)
        self.approval = fingerprint(asdict(self.review))
        with self.assertRaises(PermissionError):
            await apply_review(self.writer, target, authority, target.document_id, self.review,
                               offline=True, ledger=self.ledger, approved=self.approval)

    async def test_M099_full_trace_default(self):
        import asyncpg
        data, settings = self.database
        self.writer = await asyncpg.connect(**settings)
        self.addAsyncCleanup(self.writer.close)
        self.assertTrue(data.samefile(await self.writer.fetchval('SHOW data_directory')))
        await self.engine._maintenance_loop.stop()
        marker = 'TRACECLEAN924'
        await self.exercise(marker)
        baseline = self.evidence.pop()
        target, keep = self.target, self.keep
        self.assertTrue(baseline['stop'])
        before = await self.traces()
        await self.engine.close()
        args = self.writer, target, self.auth, target.document_id
        for reviewed, offline in ((None, True), (self.approval, False)):
            with self.assertRaises(PermissionError):
                await apply_review(*args, self.review, ledger=self.ledger, approved=reviewed, offline=offline)
        with self.assertRaises(PermissionError):
            await apply_review(self.writer, target, self.auth, keep.document_id, self.review,
                               ledger=self.ledger, approved=self.approval, offline=True)
        # A mismatch in the final row rolls back even the earlier matching rows.
        key, _, final = self.review.rows[-1]
        stale = replace(self.review, rows=self.review.rows[:-1] + ((key, '0' * 64, final),))
        with self.assertRaisesRegex(ValueError, 'changed since review'):
            await apply_review(*args, stale, ledger=self.ledger, approved=fingerprint(asdict(stale)), offline=True)
        self.assertEqual(await self.traces(), before)
        receipt = await apply_review(*args, self.review, ledger=self.ledger, approved=self.approval, offline=True)
        self.assertEqual(receipt['changed'], len(self.review.rows))
        again = await apply_review(*args, self.review, ledger=self.ledger, approved=self.approval, offline=True)
        self.assertEqual(again['changed'], 0)
        local = self.files.erase(target.document_id, authorized=True)
        self.assertTrue(local['online_complete'])
        project = erase_project(self.ledger, target.document_id, authorized=True)
        self.assertEqual((project['events'], project['status']), (1, 'cleared'))
        self.assertNotIn(marker.encode(), self.ledger.path.read_bytes())
        self.assertIn(keep.value.encode(), self.ledger.path.read_bytes())
        manifest = self.files.restore_manifest()
        self.assertEqual(manifest['excluded'], dict.fromkeys(self.layers, 1))
        self.assertEqual(manifest['backup_days'], 14)
        restored = self.files.restore(data.parent / 'restored')
        for copy in (restored, self.files):
            self.assertEqual(len(list(copy.online.iterdir())), len(self.layers))
            for p in copy.online.iterdir():
                self.assertNotIn(marker, p.read_text('utf-8'))
                self.assertIn(keep.value, p.read_text('utf-8'))
        progress = local_progress(local, project, manifest, restored=True)
        self.assertFalse(progress['stop'], progress['reasons'])
        count, after = await self.marker_counts(marker)
        self.assertEqual(count, baseline['tablesScanned'])
        self.assertFalse(after)
        current = await self.traces()
        self.assertEqual(before.keys(), current.keys())
        for key, r in before.items():
            if key in self.combined:
                self.assertIn(keep.line, str(current[key]['input']))
            if key in self.combined | self.named:
                self.assertEqual({**r, 'input': current[key]['input']}, current[key])
            else:
                self.assertEqual(current[key], r)
        self.evidence.append(dict(scenario='M099', engine='1.4.1', providers='scripted',
            policy='reviewed_offline_embedding_inputs', singleBank=True,
            baselineResiduals=baseline['after'], tablesScanned=count, after=after,
            recheckedUnrelated=len(before) - receipt['changed'], preservedMixedFragments=len(self.combined),
            receipt=receipt, changedOnRetry=again['changed'], independentScanClean=not after,
            earlierEditsRolledBack=True, local=local['layers'], ledger=project['status'], localProgress=progress,
            retainedBackupDays=manifest['backup_days'], excludedFromRestore=manifest['excluded'],
            limits=['explicit approval', 'known lineage only', 'offline public schema', 'single bank',
                    'canonical embedding text', 'logical deletion only']))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite([TraceExercise('test_M099_full_trace_default')])


if __name__ == '__main__':
    from .pg_fixture import run_isolated
    run_isolated(TraceExercise, __doc__)
