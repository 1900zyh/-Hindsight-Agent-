"""Exercise the two-step correction receipt protocol with isolated ledgers."""
from dataclasses import replace
import json
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from memory_guard import Claim, Ledger, Scope
from memory_guard.host_reader import CorrectionProgressRequest, VerifiedHostReader
from memory_guard.pages import Pages


class HostCorrectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_M017_M084_M085_independent_status_and_delivery_recheck(self):
        for client in ('codex', 'dsh'):
            with self.subTest(client=client), TemporaryDirectory() as root:
                scope = Scope(client, 'fixture-progress')
                db = Ledger(root, scope, create=True, clock=lambda: 60)
                claim = Claim('fixture-name', 'decision', branch='test')
                pages = Pages(db)
                pages.register('fixture-page', [claim])
                for event, value, action in (('fixture-old', '6', 'fact'), ('fixture-new', '7', 'correct')):
                    db.record(claim, event_id=event, source=event, action=action,
                              expected=db.revision, value=value, kind='decision')
                sources = SimpleNamespace(scope=scope, bank='fixture-bank', engine=object(), request=object())
                selected = CorrectionProgressRequest(scope, 'test', 'fixture-new')
                prompt = '这次更正处理到哪一步？'
                reader = VerifiedHostReader(db, sources, (), branch='test',
                                            correction_lookup=lambda q: selected if q == prompt else None)

                async def call(op, query='', branch='test'):
                    return await reader.request(client, scope.project, op, query, branch)

                before = db.path.read_bytes()
                initial = await call('context', prompt)
                self.assertEqual(await call('revision'), dict(revision=initial['revision'], context=''))
                self.assertEqual(db.path.read_bytes(), before)
                row = json.loads(initial['context'])
                self.assertIs(row['更正已保存'], True)
                self.assertIs(row['旧结论已停用'], True)
                self.assertIs(row['允许执行'], False)
                self.assertEqual((row['本地回读通过'], row['关联页面']), (0, 1))
                self.assertNotIn('fixture-', initial['context'] + initial['answer'])
                await call('context', prompt)
                draft = replace(pages.draft('fixture-page', 'Progress'), refreshed='60')
                self.assertEqual(pages.verify(draft, draft), 'verified')
                with self.assertRaises(RuntimeError):
                    await call('revision')
                latest = await call('context', prompt)
                self.assertEqual(json.loads(latest['context'])['本地回读通过'], 1)
                self.assertIn('本地回读通过 1/1', latest['answer'])
                self.assertNotIn('已同步', latest['answer'])
                await call('revision')
                await call('context', prompt)
                selected = None
                with self.assertRaises(RuntimeError):
                    await call('revision')
                selected = CorrectionProgressRequest(Scope('dsh' if client == 'codex' else 'codex', scope.project),
                                                     'test', 'fixture-new')
                with self.assertRaises(PermissionError):
                    await call('context', prompt)
                selected = CorrectionProgressRequest(scope, 'test', 'fixture-other')
                missing = await call('context', prompt)
                self.assertEqual(missing['answer'], '此次更正进度待核验。')
                await call('revision')
                with self.assertRaises(PermissionError):
                    await call('context', prompt, branch='other')
                self.assertNotIn('更正已保存', (await call('context', 'fixture-new'))['context'])
                await call('revision')
