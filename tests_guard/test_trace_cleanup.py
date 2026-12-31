"""Offline trace review rejects fragments, missing ownership and stale approvals."""
from dataclasses import asdict, replace
import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from memory_guard import Claim, Ledger, Scope
from memory_guard.hindsight import SourceSpec
from memory_guard.ledger import fingerprint
from memory_guard.privacy import PrivacyStore
from memory_guard.trace_cleanup import _change, apply_review, review_traces
from memory_guard.turns import turn_key


def entry(*texts, **kwargs):
    record = dict(id=str(uuid4()), bank_id='one', scope='embedding_document', metadata={},
                  input={'texts': list(texts)}, total_tokens=22)
    record.update(kwargs)
    return dict(id=record['id'], bank_id=record['bank_id'], scope=record['scope'], body=json.dumps(record))


def source():
    return SourceSpec(Scope('codex', 'synthetic'), 'one', Claim('driver', 'version'),
                      'R7', 'driver', 'r1', str(uuid4()))


class FragmentTests(unittest.TestCase):
    def test_M099_whole_fragments_preserve_siblings_and_non_content_fields(self):
        spec = source()
        line, other = spec.line, 'panel / version = P5'
        for raw, expected, fields in (
            ([line, other], ['[withdrawn]', other], dict(scope='embedding_query')),
            ([other + '. ' + line + '.'], [other + '. [withdrawn].'], {}),
            ([line + '. ' + other + '.'], ['[withdrawn]. ' + other + '.'], {}),
            (['driver Previous ' + line], ['driver Previous [withdrawn]'], dict(operation='mental_model_write')),
            (['driver ' + line + '\n'], ['driver [withdrawn]\n'], dict(operation='refresh_mental_model')),
            ([line + ' (happened in January 2026)'], ['[withdrawn] (happened in January 2026)'],
             dict(metadata={'document_id': spec.document_id})),
        ):
            with self.subTest(texts=raw):
                row = entry(*raw, **fields)
                old = json.loads(row['body'])
                payload, signature = _change(row, spec, ())
                self.assertEqual(payload, {'texts': expected})
                self.assertEqual(signature, (row['id'], fingerprint(old), fingerprint({**old, 'input': payload})))
                self.assertEqual(json.loads(row['body']), old)

    def test_M099_partial_component_or_value_is_never_removed(self):
        spec = source()
        line = spec.line
        for text in ('front-' + line, 'agent / ' + line, '版' + line, 'quote: ' + line,
                     line + '0', line + '.1', line + '-rc', line + '+dev', line + '/mac',
                     line + ' LTS', line + ' (staging)', line + ' / debug', line + '，已归档',
                     'prefix. ' + line + '.', line + '. other sentence.', line + '. ' + line + '.'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                _change(entry(text), spec, ())
        with self.assertRaises(ValueError):
            _change(entry(line, line + '.2'), spec, ())
        with self.assertRaises(ValueError):
            _change(entry('another ' + line, operation='mental_model_write'), spec, ())

    def test_M099_inconsistent_identity_or_unreviewed_input_stays_unmodified(self):
        spec = source()
        for options in (dict(bank_id='other'), dict(scope='generation'), dict(input={'texts': [spec.line], 'extra': 1}),
                        dict(metadata={'revision': 'r2'}), dict(metadata={'document_id': 'other'}),
                        dict(metadata={'client': 'dsh'}), dict(metadata={'project': 'different'}),
                        dict(metadata={'project_id': 'different'}), dict(metadata={'source_client': 'dsh'})):
            with self.subTest(options=options), self.assertRaises(ValueError):
                _change(entry(spec.line, **options), spec, ())
        unassigned = entry(spec.line, bank_id=None)
        with self.assertRaises(ValueError):
            _change(unassigned, spec, ())
        self.assertEqual(_change(unassigned, spec, (unassigned['id'],))[0], {'texts': ['[withdrawn]']})
        with self.assertRaises(ValueError):
            _change(dict(unassigned, bank_id='one'), spec, ())

    def test_M099_json_escaping_does_not_hide_residual_text(self):
        spec = replace(source(), value='a"b\\c')
        with self.assertRaisesRegex(ValueError, 'unhandled'):
            _change(entry(spec.line, error=spec.line), spec, ())


class TraceReviewTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.spec = source()
        self.home = self.enterContext(TemporaryDirectory())
        self.ledger = Ledger(self.home, self.spec.scope, create=True)
        self.store = self.enterContext(PrivacyStore(self.ledger.directory.parent / 'privacy.sqlite3', 'codex'))
        self.turn = turn_key(self.spec.scope.project, 'original')
        self.record('original')
        self.row = entry(self.spec.line)
        self.conn = MagicMock()
        self.conn.fetchval = AsyncMock(return_value='on')
        self.conn.fetchrow = AsyncMock(return_value=('isolated', 'public', 1, 42, ['one'], 'copy-a', '100'))
        self.conn.fetch = AsyncMock(return_value=[self.row])
        self.conn.is_in_transaction.return_value = False
        self.conn.execute = AsyncMock()
        self.args = self.conn, self.spec, self.store, 'original'

    def record(self, name):
        ref = self.store.turn_ref(turn_key(self.spec.scope.project, name))
        self.ledger.record(self.spec.claim, event_id=name, source=self.spec.source,
                           kind=self.spec.kind, value=self.spec.value, turn_ref=ref)

    async def review(self):
        return await review_traces(*self.args, [self.row['id']], ledger=self.ledger)

    async def test_M099_review_requires_one_bank_read_only_and_unique_turn_owner(self):
        self.conn.fetchval.return_value = 'off'
        with self.assertRaisesRegex(ValueError, 'read-only'):
            await self.review()
        self.conn.fetchval.return_value = 'on'
        self.conn.fetchrow.return_value = ('test', 'public', 1, 42, ['one', 'two'])
        with self.assertRaisesRegex(ValueError, 'dedicated'):
            await self.review()
        self.record('another')
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            await self.review()
        self.conn.execute.assert_not_called()

    async def test_M099_approval_binds_exclusion_selection_and_offline_copy(self):
        review = await self.review()
        approval = fingerprint(asdict(review))
        self.assertNotIn(self.spec.line, str(review))
        with self.assertRaises(PermissionError):
            await apply_review(*self.args, review, ledger=self.ledger, offline=True, approved=approval)
        self.store.block(self.turn)
        for item, agreed, isolated in ((review, None, True), (review, approval, 1),
                                       (replace(review, rows=()), approval, True)):
            with self.subTest(offline=isolated), self.assertRaises(PermissionError):
                await apply_review(*self.args, item, ledger=self.ledger, offline=isolated, approved=agreed)
        self.conn.transaction.assert_not_called()
        self.conn.execute.assert_not_called()

    async def test_M099_review_cannot_cross_authorities_or_reuse_a_different_claim(self):
        with PrivacyStore(self.ledger.directory / 'other.sqlite3', 'codex') as other:
            with self.assertRaisesRegex(ValueError, 'wrong privacy authority'):
                await review_traces(self.conn, self.spec, other, 'original', [self.row['id']], ledger=self.ledger)
        self.ledger.record(Claim('other', 'version'), event_id='mixed', source=self.spec.source,
                           kind=self.spec.kind, value=self.spec.value, turn_ref=self.store.turn_ref(self.turn))
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            await self.review()
        self.conn.execute.assert_not_called()

    async def test_M099_approved_review_cannot_cross_projects_or_reuse_a_clone(self):
        review = await self.review()
        approval = fingerprint(asdict(review))
        self.store.block(self.turn)
        peer = Ledger(self.home, Scope('codex', 'peer'), create=True)
        with self.assertRaisesRegex(ValueError, 'wrong project'):
            await apply_review(*self.args, review, ledger=peer, offline=True, approved=approval)
        self.conn.fetchrow.return_value = ('isolated', 'public', 1, 42, ['one'], 'copy-b', '100')
        with self.assertRaisesRegex(ValueError, 'database changed'):
            await apply_review(*self.args, review, ledger=self.ledger, offline=True, approved=approval)
        self.assertTrue(all(call.args[0].startswith('LOCK TABLE') for call in self.conn.execute.await_args_list))
