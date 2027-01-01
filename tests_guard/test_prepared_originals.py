"""Synthetic protected preparation identities and fresh consumption review."""
from dataclasses import asdict, replace
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memory_guard import Ledger, Scope
from memory_guard.prepared_originals import PreparedObservation, PreparedOriginals
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import HostTurn, turn_key


class PreparedOriginalTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory(prefix='prepared-original-')))
        self.scope = Scope('dsh', 'synthetic-preparation')
        self.ledger = Ledger(self.home, self.scope, create=True)
        self.policy = self.ledger.directory.parent / 'privacy.sqlite3'
        with PrivacyStore(self.policy, self.scope.client):
            pass
        self.index = PreparedOriginals(self.ledger, bank_id='selected')
        self.admission = dict(session_id='session-50', message_id='message-50', request_id='request-50',
                              owner=True, primary_session=True, scope_identity='scope-50')
        self.turn = HostTurn('dsh', 'dsh', self.scope.project,
            json.dumps(['session-50', 'message-50'], separators=(',', ':')),
            'user', 'driver / version = PREPARED50', version='v1')
        self.message_digest = hashlib.sha256(b'actual complete synthetic SDK message').hexdigest()

    def prepare(self, turn=None, admission=None, **kwargs):
        return self.index.prepare(turn or self.turn, admission or self.admission,
            message_digest=kwargs.pop('message_digest', self.message_digest),
            recheck=kwargs.pop('recheck', lambda: True), **kwargs)

    def observation(self, **kwargs):
        value = PreparedObservation('dsh', self.scope.project, 'selected', self.admission,
            self.turn.version, self.message_digest, 'consumed', self.turn.text, True)
        return replace(value, **kwargs)

    def confirm(self, observation=None, **kwargs):
        return self.index.confirm(self.turn.turn_id, observation or self.observation(),
            recheck=kwargs.pop('recheck', lambda: True), **kwargs)

    def assert_no_plaintext(self, *texts):
        for path in self.home.rglob('*'):
            if path.is_file():
                raw = path.read_bytes()
                for text in texts:
                    self.assertNotIn(text.encode('utf-8'), raw, str(path))
                    self.assertNotIn(text.encode('utf-16-le'), raw, str(path))

    def test_M020_preparation_survives_reopen_but_never_proves_acceptance(self):
        receipt = self.prepare()
        self.assertEqual(receipt['status'], 'prepared')
        reopened = PreparedOriginals(Ledger(self.home, self.scope), bank_id='selected')
        prepared, = reopened.pending(recheck=lambda: True)
        self.assertEqual(prepared, dict(sequence=receipt['sequence'], turn_id=self.turn.turn_id,
            source_version='v1', admission=self.admission, message_digest=self.message_digest))
        self.assertNotIn('text', prepared)
        for state in ('prepared', 'accepted', 'queued', 'removed', 'changed', 'missing'):
            self.assertIsNone(reopened.confirm(self.turn.turn_id, self.observation(state=state), recheck=lambda: True))
        self.assertIsNone(reopened.confirm(self.turn.turn_id, self.observation(durable=False), recheck=lambda: True))
        self.assertEqual(reopened.confirm(self.turn.turn_id, self.observation(), recheck=lambda: True), self.turn)
        self.assertEqual(len(reopened.pending(recheck=lambda: True)), 1)
        self.assertEqual(self.ledger.revision, 0)
        self.assert_no_plaintext(self.turn.text, self.turn.turn_id, self.admission['request_id'])

    def test_M020_preparation_commits_before_child_process_exit(self):
        code = r'''
import json, os, sys
sys.path.insert(0, sys.argv[1])
from memory_guard import Ledger, Scope
from memory_guard.prepared_originals import PreparedOriginals
from memory_guard.turns import HostTurn
data=json.load(sys.stdin)
index=PreparedOriginals(Ledger(sys.argv[2], Scope('dsh','synthetic-preparation')), bank_id='selected')
data['turn']['sources']=tuple(data['turn']['sources'])
data['turn']['sensitive']=tuple(data['turn']['sensitive'])
turn=HostTurn(**data['turn'])
assert index.prepare(turn,data['admission'],message_digest=data['digest'],recheck=lambda:True)['status']=='prepared'
os._exit(76)
'''
        run = subprocess.run([sys.executable, '-I', '-B', '-X', 'utf8', '-c', code,
            str(Path(__file__).resolve().parents[1]), str(self.home)],
            input=json.dumps(dict(turn=asdict(self.turn), admission=self.admission, digest=self.message_digest)).encode(),
            cwd=self.home, capture_output=True, timeout=20,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.assertEqual(run.returncode, 76, run.stderr.decode(errors='replace'))
        self.assertEqual(self.confirm(), self.turn)
        self.assertEqual(len(self.index.pending(recheck=lambda: True)), 1)

    def test_M020_message_content_versions_and_identity_cannot_be_replaced(self):
        first = self.prepare()
        self.assertEqual(self.prepare()['status'], 'duplicate')
        for turn, admission, digest in (
                (replace(self.turn, text='driver / version = EDITED50'), self.admission, self.message_digest),
                (replace(self.turn, version='v2'), self.admission, self.message_digest),
                (self.turn, dict(self.admission, request_id='other-request'), self.message_digest),
                (self.turn, self.admission, 'b' * 64)):
            self.assertEqual(self.prepare(turn, admission, message_digest=digest)['status'], 'conflict')
        self.assertEqual(self.confirm(), self.turn)
        self.assertEqual(self.index.pending(recheck=lambda: True)[0]['sequence'], first['sequence'])

    def test_M020_edited_removed_or_foreign_observation_never_releases_old_text(self):
        self.prepare()
        changes = [dict(text='driver / version = EDITED50'), dict(source_version='v2'),
            dict(message_digest='a' * 64), dict(client='codex'), dict(project='another'), dict(bank_id='other'),
            dict(admission=dict(self.admission, request_id='another')),
            dict(admission=dict(self.admission, message_id='another')), dict(durable=1), dict(text=None)]
        for change in changes:
            self.assertIsNone(self.confirm(self.observation(**change)), change)
        self.assertEqual(self.confirm(), self.turn)

    def test_M020_only_current_strict_synchronous_grant_allows_access(self):
        for verdict in (False, None, 1, 'true'):
            self.assertEqual(self.prepare(recheck=lambda: verdict)['status'], 'blocked')
        self.assertEqual(self.index.pending(recheck=lambda: True), [])
        self.prepare()
        for verdict in (False, None, 1, 'true'):
            self.assertEqual(self.index.pending(recheck=lambda: verdict), [])
            self.assertIsNone(self.confirm(recheck=lambda: verdict))
        async def asynchronous():
            return True
        self.assertEqual(self.prepare(recheck=asynchronous)['status'], 'blocked')
        self.assertEqual(self.index.pending(recheck=asynchronous), [])
        self.assertIsNone(self.confirm(recheck=asynchronous))
        self.assertEqual(self.confirm(), self.turn)

    def test_M020_no_record_and_later_parent_exclusion_block_before_decryption(self):
        self.assertEqual(self.prepare(replace(self.turn, record=False))['status'], 'excluded')
        self.assertEqual(self.prepare()['status'], 'excluded')
        other_admission = dict(self.admission, message_id='derived-message')
        other = replace(self.turn, turn_id=json.dumps(['session-50', 'derived-message'], separators=(',', ':')),
                        sources=('parent-turn',))
        self.assertEqual(self.prepare(other, other_admission)['status'], 'prepared')
        with PrivacyStore(self.policy, self.scope.client) as policy:
            policy.block(turn_key(self.scope.project, 'parent-turn'))
        with patch('memory_guard.prepared_originals._unseal', side_effect=AssertionError('must not decrypt')) as unseal:
            self.assertEqual(self.index.pending(recheck=lambda: True), [])
            self.assertIsNone(self.index.confirm(other.turn_id, self.observation(
                admission=other_admission, text=other.text), recheck=lambda: True))
            unseal.assert_not_called()

    def test_M020_redaction_protects_raw_digest_but_handoff_contains_only_sanitized_text(self):
        turn = replace(self.turn, text='SAFE50 PRIVATE_LITERAL50', sensitive=('PRIVATE_LITERAL50',))
        self.assertEqual(self.prepare(turn)['status'], 'prepared')
        self.assertIsNone(self.confirm(self.observation(text='SAFE50 [REDACTED]')))
        confirmed = self.confirm(self.observation(text=turn.text))
        self.assertIsInstance(confirmed, HostTurn)
        self.assertIn('SAFE50', confirmed.text)
        self.assertNotIn('PRIVATE_LITERAL50', confirmed.text)
        self.assertEqual(confirmed.sensitive, ())
        self.assert_no_plaintext('SAFE50', 'PRIVATE_LITERAL50', turn.text)

    def test_M020_protection_failure_and_unsafe_metadata_have_no_plaintext_fallback(self):
        with patch('memory_guard.prepared_originals._seal', side_effect=RuntimeError('PRIVATE_ERROR50')):
            self.assertEqual(self.prepare(), dict(status='blocked', reason='protection'))
        self.assertEqual(self.index.pending(recheck=lambda: True), [])
        self.assertEqual(self.prepare(replace(self.turn, context='PRIVATE_LITERAL50',
            sensitive=('PRIVATE_LITERAL50',)))['status'], 'blocked')
        self.assertEqual(self.prepare(message_digest='A' * 64)['status'], 'blocked')
        self.assertEqual(self.prepare(admission=dict(self.admission, grants=True))['status'], 'blocked')
        self.assert_no_plaintext(self.turn.text, 'PRIVATE_ERROR50', 'PRIVATE_LITERAL50')

    def test_M020_project_bank_or_policy_replacement_is_rejected(self):
        self.prepare()
        with self.assertRaisesRegex(ValueError, '^invalid preparation index$'):
            PreparedOriginals(self.ledger, bank_id='other-bank')
        self.assertEqual(self.prepare(replace(self.turn, project='foreign'))['status'], 'blocked')
        old = self.policy.with_name('previous-privacy.sqlite3')
        self.policy.rename(old)
        with PrivacyStore(self.policy, self.scope.client):
            pass
        self.assertEqual(self.index.pending(recheck=lambda: True), [])
        self.assertIsNone(self.confirm())
        self.assertEqual(self.prepare()['status'], 'blocked')
        with self.assertRaisesRegex(ValueError, '^invalid preparation index$'):
            PreparedOriginals(self.ledger, bank_id='selected')

    def test_M020_grant_revoked_during_protection_does_not_prepare(self):
        from memory_guard.prepared_originals import _seal
        allowed = True
        def seal(*args):
            nonlocal allowed
            value = _seal(*args)
            allowed = False
            return value
        with patch('memory_guard.prepared_originals._seal', side_effect=seal):
            self.assertEqual(self.prepare(recheck=lambda: allowed)['status'], 'blocked')
        self.assertEqual(self.index.pending(recheck=lambda: True), [])


if __name__ == '__main__':
    unittest.main()
