"""A changed host registration must invalidate even a still-current value."""
from dataclasses import replace
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock

from memory_guard import Claim, Ledger, Scope
from memory_guard.hindsight import HindsightSources
from memory_guard.host_reader import BranchLabelBinding, VerifiedHostReader


class BranchReceipts(IsolatedAsyncioTestCase):
    prompt = '西库的批次校对现在采用什么方案？只答方案名。'

    def setUp(self):
        self.now = 100
        self.scope = Scope('codex', 'logistics')
        self.db = Ledger(self.enterContext(TemporaryDirectory()), self.scope, create=True, clock=lambda: self.now)
        self.sources = HindsightSources(object(), object(), self.scope, 'inventory')
        self.binding = BranchLabelBinding(self.scope, 'inventory', 'west', ('西库',), 'registry-proof', 4, 120)
        self.lookup = Mock(return_value=self.binding)
        for branch, name in [('west', '双人校对'), ('east', '抽样校对')]:
            self.db.record(Claim('批次校对', 'decision', branch=branch), value=name, kind='decision',
                           source=branch, event_id=branch)

    def host(self, **options):
        return VerifiedHostReader(self.db, self.sources, (), branch='west', branch_label_lookup=self.lookup,
                                  **options)

    async def test_M064_M081_recheck_without_exposing_the_mapping_receipt(self):
        for replacement in (None, replace(self.binding, revision=5), replace(self.binding, source='replacement'),
                            replace(self.binding, labels=('临时库',)), replace(self.binding, branch='east'),
                            replace(self.binding, bank='other'), replace(self.binding, scope=Scope('dsh', 'logistics'))):
            self.lookup.return_value = self.binding
            host = self.host()
            preview = await host.request('codex', 'logistics', 'context', self.prompt, 'west')
            self.assertEqual(preview['answer'], '双人校对')
            self.assertNotRegex(str(preview), 'registry-proof|抽样校对')
            self.lookup.return_value = replacement
            with self.assertRaises(PermissionError):
                await host.request('codex', 'logistics', 'revision', branch='west')
            self.lookup.return_value = self.binding
            with self.assertRaises(PermissionError):
                await host.request('codex', 'logistics', 'context', self.prompt, 'west')
        self.assertTrue(all(not call.args and not call.kwargs for call in self.lookup.call_args_list))

    async def test_M064_M091_expiry_or_unavailable_registration_stops_the_channel(self):
        host = self.host()
        await host.request('codex', 'logistics', 'context', self.prompt, 'west')
        self.now = 120
        with self.assertRaises(PermissionError):
            await host.request('codex', 'logistics', 'revision', branch='west')
        self.now = 100
        with self.assertRaises(PermissionError):
            await host.request('codex', 'logistics', 'context', self.prompt, 'west')
        host = self.host()
        self.lookup.side_effect = OSError('private source')
        with self.assertRaises(PermissionError) as caught:
            await host.request('codex', 'logistics', 'context', self.prompt, 'west')
        self.assertNotIn('private source', str(caught.exception))

    async def test_M017_M064_revoke_at_the_synchronous_write_boundary(self):
        host = self.host()
        sent = []
        self.lookup.side_effect = [self.binding, self.binding, None]
        self.assertFalse(await host.send_answer('codex', 'logistics', self.prompt, sent.append, 'west'))
        self.assertEqual(len(sent), 1)
        self.assertNotRegex(sent[0], '双人校对|抽样校对|registry-proof')
        self.lookup.side_effect = None
        with self.assertRaises(PermissionError):
            await host.send_answer('codex', 'logistics', self.prompt, sent.append, 'west')
        self.assertEqual(len(sent), 1)
        self.assertTrue(await self.host().send_answer('codex', 'logistics', self.prompt, sent.append, 'west'))
        self.assertEqual(sent[-1], '双人校对')

    async def test_M081_registration_source_hold_revokes_the_binding(self):
        host = self.host()
        with self.db.connect(write=True) as db:
            db.execute('INSERT INTO source_holds VALUES (?, ?)', (self.binding.source, 'invalidated'))
        with self.assertRaises(PermissionError):
            await host.request('codex', 'logistics', 'context', self.prompt, 'west')
        with self.assertRaises(PermissionError):
            self.host()

    def test_reject_inconsistent_or_mutable_binding(self):
        for bad in (dict(labels=['西库']), dict(labels=(' ',)), dict(revision=True), dict(expires=float('nan')),
                    dict(source=''), dict(labels=())):
            with self.assertRaises(ValueError):
                replace(self.binding, **bad)
        with self.assertRaises(ValueError):
            self.host(branch_labels=('西库',))
