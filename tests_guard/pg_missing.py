"""M081. Recheck six fully orphaned pages and an independent control.

Run against Hindsight 1.4.1 using --pg-bin <PostgreSQL binaries>. Every page
has two distinct committed originals. The language and embedding providers
are scripted. Only the disposable local cluster is allowed.
"""
import json
import unittest
from unittest.mock import AsyncMock, patch

from memory_guard import Ledger
from memory_guard.pages import Pages
from memory_guard.reader import read_verified, stream_verified
from . import pg_reprocess


class MissingReferences(pg_reprocess.Reprocess):
    evidence = []

    async def publish(self, name, specs):
        from hindsight_api.engine.response_models import ReflectResult
        page = await self.engine.create_page(self.bank, name, 'version', 'Pending verification',
            trigger={'refresh_after_consolidation': False, 'fact_types': ['world']}, request_context=self.request)
        model = page['mental_model_id']
        self.pages.register(model, [spec.claim for spec in specs])
        draft = self.pages.draft(model, name)
        candidate = ReflectResult(text=draft.content, based_on={
            'world': [dict(id=spec.fact_id, text=spec.line) for spec in specs]})
        with patch.object(self.engine, 'reflect_async', AsyncMock(return_value=candidate)):
            refreshed = await self.engine.refresh_mental_model(self.bank, model, mode='full',
                                                               request_context=self.request)
        written = self.sources.snapshot(refreshed, revision=draft.revision)
        self.assertCountEqual(written.references, [spec.fact_id for spec in specs])
        verified = await self.sources.verify_page(self.pages, written, specs)
        self.assertEqual(verified['status'], 'verified')
        self.assertEqual(verified['context'], draft.content)
        self.assertTrue(self.pages.current(written)['verified'])
        return page['id'], written

    async def inspect_page(self, page_id, written):
        # This connection was opened read-only, independently of the engine.
        row = await self.db.fetchrow('''SELECT m.content, m.reflect_response, m.last_memory_seen_at
            FROM knowledge_pages AS p JOIN mental_models AS m
            ON m.bank_id=p.bank_id AND m.id=p.mental_model_id
            WHERE p.bank_id=$1 AND p.id=$2 AND m.id=$3''', self.bank, page_id, written.page)
        self.assertEqual(row['content'], written.content)
        refs = [item['id'] for item in json.loads(row['reflect_response'])['based_on']['world']]
        self.assertCountEqual(refs, written.references)
        active = await self.db.fetch('''SELECT id::text FROM memory_units
            WHERE bank_id=$1 AND id=ANY($2::uuid[])''', self.bank, refs)
        self.assertIsNotNone(row['last_memory_seen_at'])
        self.assertFalse(await self.db.fetchval('''SELECT EXISTS(SELECT 1 FROM memory_units
            WHERE bank_id=$1 AND updated_at>$2)''', self.bank, row['last_memory_seen_at']))
        body = await self.engine.get_page(self.bank, page_id, request_context=self.request)
        self.assertEqual(body['content'], written.content)
        detail = await self.engine.get_mental_model(self.bank, written.page, request_context=self.request)
        self.assertEqual(detail['content'], written.content)
        return dict(references=sorted(refs), active=sorted(r[0] for r in active),
                    detailStale=detail['is_stale'], rawTextRetained=True, newerUnits=False)

    async def listing(self):
        listing = await self.engine.list_mental_models(self.bank, with_staleness=True, request_context=self.request)
        self.assertEqual(listing.total, 7)
        return {row['id']: row['is_stale'] for row in listing.items}

    async def test_M081_six_pages_lose_every_reference(self):
        self.pages = Pages(self.ledger)
        groups = {}
        for index, name in enumerate(('alpha', 'bravo', 'charlie', 'delta', 'echo', 'foxtrot', 'control')):
            groups[name] = [await self.retain(name + side, f'R{index}{side.upper()}') for side in 'ab']
        # Prime all seven pages only after the last retain. Loss of an original
        # must trigger review even in the absence of any newer memory unit.
        published = {name: await self.publish(name, specs) for name, specs in groups.items()}
        before, initial = {}, await self.listing()
        for name, (page_id, written) in published.items():
            snapshot = before[name] = await self.inspect_page(page_id, written)
            self.assertFalse(initial[written.page] or snapshot['detailStale'])
            self.assertEqual(snapshot['active'], snapshot['references'])
            self.assertEqual(len(set(snapshot['active'])), 2)
        self.assertFalse(self.pages.pending())
        cached = await read_verified(self.ledger, self.sources, groups['alpha'], 'alphaa')
        self.assertEqual(cached['injected'], [groups['alpha'][0].source])
        for name, specs in groups.items():
            if name == 'control':
                continue
            for spec in specs:
                deleted = await self.engine.delete_document(spec.document_id, self.bank, request_context=self.request)
                self.assertEqual((deleted['document_deleted'], deleted['memory_units_deleted']), (1, 1))
        listing = await self.listing()
        interrupted = stream_verified(self.ledger, cached, ['Stale text'], self.sources, groups['alpha'])
        notice, = [chunk async for chunk in interrupted]
        self.assertNotIn('Stale text', notice)
        self.assertIn('核验', notice)
        observed = []
        for name, (page_id, written) in published.items():
            specs = groups[name]
            keep = name == 'control'
            after = await self.inspect_page(page_id, written)
            self.assertEqual(after['active'], before[name]['active'] if keep else [])
            self.assertFalse(listing[written.page])
            self.assertEqual(after['detailStale'], not keep)
            verified = await self.sources.verify_page(self.pages, written, specs)
            self.assertEqual(verified['status'], 'verified' if keep else 'missing_document')
            current = self.pages.current(written)
            self.assertEqual(current['verified'], keep)
            self.assertEqual(current['context'], verified['context'])
            self.assertEqual(verified['context'], written.content.strip() if keep else '')
            live = await read_verified(self.ledger, self.sources, specs, specs[0].document_id)
            self.assertEqual(live['injected'], [specs[0].source] if keep else [])
            for spec in specs:
                self.assertEqual(self.ledger.resolve(spec.claim)['status'], 'verified' if keep else 'unverified')
                self.assertEqual(spec.value in live['context'], keep and spec == specs[0])
            observed.append(dict(page=page_id, model=written.page, label=name, control=keep,
                originals=[dict(document=s.document_id, source=s.source, fact=s.fact_id) for s in specs],
                before=before[name], after=after, listStale=listing[written.page], status=verified['status'],
                pageVerified=current['verified'], injected=live['injected'], context=verified['context']))
        # Reopen both the ledger and the queue. No duplicate or unrelated job.
        reopened = Pages(Ledger(self.database[0].parent / 'guard', self.scope))
        jobs = reopened.pending(due_only=True)
        self.assertCountEqual([j['page'] for j in jobs], [r['model'] for r in observed if not r['control']])
        for row in observed:
            self.assertEqual(reopened.current(published[row['label']][1])['verified'], row['control'])
            job = next((j for j in jobs if j['page'] == row['model']), None)
            row['pendingReason'] = job['reason'] if job else None
            self.assertEqual(row['pendingReason'], None if row['control'] else 'missing_document')
        lost = sum(bool(row['before']['active']) and not row['after']['active'] for row in observed)
        self.assertEqual(lost, 6)
        self.evidence.append(dict(scenario='M081', engine='1.4.1', providers='scripted',
                                  pages=observed, invalidPages=lost, pending=len(jobs), oldStreamBlocked=True))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite([MissingReferences('test_M081_six_pages_lose_every_reference')])


if __name__ == '__main__':
    from .pg_fixture import run_isolated
    run_isolated(MissingReferences, __doc__, metadata=True)
