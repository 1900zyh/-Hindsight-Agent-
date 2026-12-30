"""Exercise the optional history import with synthetic events and a private database."""

from contextlib import redirect_stdout
from io import BytesIO, StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlsplit

from dsh_prefs import bank, detect, history, prefs, semantic, workspace


BRIEF = '以后回答简短一些'
WEAK = '我喜欢简短回答'
LONG = '以后回答详细些'
ZH = '以后用中文回答'
A, B, C = 'coding-agent::sample-project', 'dsh-beta', 'dsh::gamma'
LABEL = ('response_length', '通用', 'brief')


def document(bid, sid):
    return {'bank_id': bid, 'id': 'conversation:' + sid, 'tags': ['source:chat', 'harness:dsh'],
            'document_metadata': {'session_id': sid, 'source': 'chat', 'harness': 'dsh'}}


def message(text, **changes):
    data = {'id': 'synthetic-message', 'role': 'user', 'source': {'kind': 'user', 'rpcId': 'rpc'},
            'content': [{'type': 'text', 'text': text}]}
    return {'type': 'user/message', 'data': {**data, **changes}}


def turn(*messages, number=1, reason='completed'):
    return [{'type': 'turn/start', 'data': {'turn': number}},
            *(message(t, id=f'm-{number}-{i}') if isinstance(t, str) else t for i, t in enumerate(messages)),
            {'type': 'turn/end', 'data': {'turn': number, 'reason': {'kind': reason}}}]


def events(sid, bid, rows, **changes):
    header = {'type': 'session', 'id': sid, 'cwd': 'synthetic/' + bid, 'isSeeded': False, **changes}
    return b''.join(json.dumps(data, ensure_ascii=False).encode() + b'\n' for data in (header, *rows))


class CompressedHistoryTests(unittest.TestCase):
    def test_read_real_concatenated_frames_and_reject_damaged_stream(self):
        try:
            from compression import zstd
        except ImportError:
            try:
                import zstandard as zstd
            except ImportError:
                self.skipTest('Install requirements-history.txt for compressed sessions')
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'test.jsonl.zstd'
        payload = events('test', A, turn(BRIEF))
        boundary = len(payload) // 2
        path.write_bytes(zstd.compress(payload[:boundary]) + zstd.compress(payload[boundary:]))
        with history._open_session(path) as stream, patch.object(workspace, 'project_key', return_value='project'):
            self.assertEqual(history._texts(stream, 'test', 'project'), [[BRIEF]])
        path.write_bytes(b'bad-frame')
        with self.assertRaises(OSError), history._open_session(path) as stream:
            stream.readline(131072)


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (self.home / 'sessions').mkdir()
        self.db = self.home / 'state' / 'test.sqlite3'
        self.enterContext(patch.object(prefs, 'DB', self.db))
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        self.enterContext(patch.object(semantic, 'available', return_value=False))
        self.sync = self.enterContext(patch.object(prefs, 'sync', return_value=0))
        self.ready = self.enterContext(patch.object(bank._Client, 'ready', return_value=True))
        self.enterContext(patch.object(workspace, 'project_key', side_effect=self.project))
        network = self.enterContext(patch('socket.socket', side_effect=AssertionError('network disabled')))
        self.addCleanup(network.assert_not_called)
        self.catalog, self.files, self.queried = {}, {}, []
        self.get = self.enterContext(patch.object(history, '_get', side_effect=self.page))
        self.open = self.enterContext(patch.object(history, '_open_session', side_effect=self.open_session))

    def project(self, cwd):
        for bid in self.catalog:
            if cwd == 'synthetic/' + bid:
                return workspace.digest_bank(bid)
        return None

    def page(self, suffix):
        # Mimic a broad search result. The importer must still select its own routes.
        url = urlsplit(suffix)
        offset = int(parse_qs(url.query)['offset'][0])
        if url.path:
            self.assertTrue(url.path.endswith('/documents'))
            bid = unquote(url.path[1:-len('/documents')])
            self.queried.append(bid)
            name, rows = 'items', self.catalog[bid]
        else:
            name, rows = 'banks', [{'bank_id': bid} for bid in self.catalog]
        return {name: rows[offset:offset + 2], 'offset': offset, 'total': len(rows)}

    def session(self, bid, sid, rows, **header):
        self.catalog.setdefault(bid, []).append(document(bid, sid))
        path = self.home / 'sessions' / 'batch' / sid / 'sample.jsonl.zstd'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        self.files[path] = events(sid, bid, rows, **header)
        return path

    def open_session(self, path):
        self.assertIn(path, self.files)
        return BytesIO(self.files[path])

    def imported(self, apply=False):
        out = StringIO()
        with redirect_stdout(out):
            result = history.run(self.home, apply=apply)
        for private in (BRIEF, WEAK, LONG, ZH, 'synthetic', 'sample-project', str(self.home)):
            self.assertNotIn(private, out.getvalue())
        return result

    def test_documents_require_unambiguous_dsh_chat_ownership(self):
        good = document(A, 'valid')
        self.assertEqual(history._session(good, A), 'valid')
        meta = good['document_metadata']
        changes = [{'bank_id': B}, {'id': 'other:valid'}, {'document_metadata': 'invalid'},
                   {'tags': []}, {'tags': good['tags'] + ['harness:codex']},
                   {'tags': good['tags'] + ['source:tool']}, {'tags': good['tags'] + [None]},
                   {'document_metadata': dict(meta, source='tool')},
                   {'document_metadata': dict(meta, harness='codex')},
                   {'document_metadata': dict(meta, session_id='wrong')}]
        for change in changes:
            with self.subTest(change=change):
                self.assertIsNone(history._session({**good, **change}, A))
        for sid in ('', '.', '..', '../peer', 'a/b', 'x' * 161):
            self.assertIsNone(history._session(document(A, sid), A))

    def test_unrelated_and_ambiguous_files_are_never_opened(self):
        valid = self.session(A, 'verified', turn(BRIEF))
        for index, bid in enumerate(('codex::one', 'codex-two', 'personal-preferences-dsh', 'dsh-../x')):
            self.session(bid, f'foreign-{index}', turn(LONG))
        self.session(A, 'foreign-agent', turn(LONG))
        self.catalog[A][-1]['document_metadata']['harness'] = 'codex'
        self.session(A, 'ambiguous-bank', turn(LONG))
        self.catalog[B] = [document(B, 'ambiguous-bank')]
        self.session(A, 'ambiguous-log', turn(LONG)).with_name('another.jsonl.zstd').touch()
        self.catalog[A].append(document(A, 'no-file'))
        stats, evidence = history.collect(self.home)
        self.assertEqual(set(self.queried), {A, B})
        self.open.assert_called_once_with(valid)
        self.assertEqual((stats['sessions'], stats['skipped']), (1, 3))
        self.assertEqual(set(evidence), {LABEL})

    def test_session_directory_link_is_never_followed(self):
        self.session(A, 'linked', turn(BRIEF))
        check = workspace._link
        root = self.home / 'sessions'
        with patch.object(workspace, '_link', side_effect=lambda p: p == root or check(p)):
            try:
                _, evidence = history.collect(self.home)
                self.assertFalse(evidence)
            except history.HistoryError:
                pass  # Refusing the entire scan is safe too.
        self.open.assert_not_called()

    def test_only_desktop_main_sessions_from_the_matching_project(self):
        for i, changes in enumerate(({'origin': 'other-agent'}, {'isSeeded': True}, {'parentSession': 'prior'},
                                     {'delegationDepth': 1}, {'id': 'mismatch'}, {'cwd': 'synthetic/' + B},
                                     {'type': 'replay'})):
            self.session(A, f'rejected-{i}', turn(LONG), **changes)
        self.session(B, 'good', turn(BRIEF))
        invalid = self.session(A, 'damaged', turn(LONG))
        self.files[invalid] += b'invalid json\n'
        stats, evidence = history.collect(self.home)
        self.assertEqual((stats['sessions'], stats['skipped'], stats['messages']), (1, 8, 1))
        self.assertEqual(set(evidence[LABEL]), {workspace.digest_bank(B)})

    def test_assistants_plugins_tools_replays_and_non_text_are_rejected(self):
        sources = ({}, {'kind': 'user'}, {'kind': 'user', 'rpcId': ' '}, {'kind': 'agent', 'rpcId': 'r'},
                   {'kind': 'plugin:context', 'rpcId': 'r'}, {'kind': 'user', 'rpcId': 'r', 'form': 'recall'},
                   {'kind': 'user', 'rpcId': 'r', 'principal': 'other'})
        blocked = [message(LONG, source=s) for s in sources]
        blocked += [message(LONG, role=r) for r in ('assistant', 'tool', 'system')]
        blocked += [message(LONG, id=' '), message(LONG, id=None),
                    message(LONG, content=[{'type': 'image', 'text': LONG}]),
                    message(LONG, content=[{'type': 'text', 'text': LONG}, {'type': 'image'}]),
                    {'type': 'tool/result', 'data': message(LONG)['data']}]
        self.session(A, 'owner', [message(LONG), *turn(*blocked, BRIEF), message(LONG)])
        stats, evidence = history.collect(self.home)
        self.assertEqual(stats['messages'], 1)
        self.assertEqual(set(evidence), {LABEL})

    def test_turn_must_be_complete_and_have_matching_positive_integer_ids(self):
        rows = []
        for number in (0, -1, True, '1', None):
            rows.extend(turn(LONG, number=number))
        for n, why in enumerate(('cancelled', 'aborted', 'failed', 'interrupted'), 1):
            rows.extend(turn(LONG, number=n, reason=why))
        mismatched = turn(LONG, number=10)
        mismatched[-1]['data']['turn'] = 11
        rows.extend(mismatched)
        rows.extend(turn(BRIEF, number=12))
        rows.extend(turn(LONG, number=13)[:-1])
        self.session(A, 'outcomes', rows)
        stats, evidence = history.collect(self.home)
        self.assertEqual(stats['messages'], 1)
        self.assertEqual(set(evidence), {LABEL})

    def test_opt_out_or_retraction_discards_the_whole_turn_only(self):
        rows = [*turn(LONG, '请不要记录', LONG), *turn(LONG, '取消刚才的要求', number=2),
                *turn('截图里写着以后回答详细些', '我的密码是虚构示例，以后回答详细些',
                      '朋友说以后回答详细些', '工具输出：以后回答详细些', number=3),
                *turn(BRIEF, number=4)]
        self.session(A, 'safety', rows)
        _, evidence = history.collect(self.home)
        self.assertEqual(set(evidence), {LABEL})

    def test_highest_confidence_per_project_and_three_project_promotion(self):
        self.session(A, 'one', turn(WEAK, WEAK))
        self.session(A, 'two', turn(WEAK))
        self.session(B, 'three', turn(WEAK))
        stats, evidence = history.collect(self.home)
        self.assertEqual(stats['messages'], 4)
        self.assertEqual(len(evidence[LABEL]), 2)
        self.assertEqual(self.imported(), {'candidate': 1})
        self.session(C, 'four', turn(WEAK))
        self.assertEqual(self.imported(), {'active': 1})
        self.session(A, 'five', turn(BRIEF))
        self.session(A, 'six', turn(WEAK))
        _, evidence = history.collect(self.home)
        self.assertEqual(len(evidence[LABEL]), 3)
        self.assertEqual(evidence[LABEL][workspace.digest_bank(A)]['score'], detect.scan(BRIEF)[0]['score'])
        self.assertFalse(self.db.exists())
        self.sync.assert_not_called()

    def test_preview_and_repeat_import_leave_votes_and_outbox_unchanged(self):
        self.session(A, 'synthetic-sid', turn(WEAK, ZH))
        counts = {'active': 1, 'candidate': 1}
        self.assertEqual(self.imported(), counts)
        self.assertFalse(self.db.parent.exists())
        self.sync.assert_not_called()
        self.assertEqual(self.imported(apply=True), counts)
        self.sync.assert_called_once_with()
        before = self.db.read_bytes()
        items = prefs.list_items()
        self.assertEqual({(row['status'], row['projects']) for row in items}, {('active', 1), ('candidate', 1)})
        self.assertEqual(prefs.pending_count(), 1)
        with prefs._db() as db:
            dump = '\n'.join(db.iterdump())
            self.assertEqual({row[0] for row in db.execute('SELECT project FROM evidence')},
                             {workspace.digest_bank(A)})
        for private in (WEAK, ZH, A, 'synthetic-sid', 'synthetic/', str(self.home)):
            self.assertNotIn(private, dump)
        self.assertEqual(self.imported(), {'protected': 2})
        self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual(self.imported(apply=True), {'protected': 2})
        self.assertEqual(prefs.list_items(), items)
        self.assertEqual(self.db.read_bytes(), before)
        self.sync.assert_called_once_with()

    def test_preview_with_existing_db_does_not_store_new_findings(self):
        prefs.save(detect.TEMPLATES['response_language', 'zh'], '通用')
        self.session(A, 'only-preview', turn(BRIEF))
        before = self.db.read_bytes()
        self.assertEqual(self.imported(), {'active': 1})
        self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual(list(self.db.parent.iterdir()), [self.db])
        self.sync.assert_not_called()

    def test_manual_edits_and_deleted_entries_take_priority_even_over_explicit_requests(self):
        prefs.save(detect.TEMPLATES['response_length', 'detailed'], '通用')
        removed = prefs.save(detect.TEMPLATES['response_language', 'zh'], '通用')
        prefs.remove(removed)
        self.session(A, 'strong', turn(BRIEF, ZH))
        before = self.db.read_bytes()
        self.assertEqual(self.imported(apply=True), {'protected': 2})
        self.assertEqual(self.db.read_bytes(), before)
        manual, = prefs.list_items()
        self.assertTrue(manual['manual'])
        self.assertEqual(manual['stance'], 'detailed')
        self.assertEqual(prefs.ignored_count(), 1)
        self.sync.assert_not_called()

    def test_uncommitted_live_turn_and_opposing_historical_stances_are_protected(self):
        self.assertTrue(prefs.stage('live', 'turn', workspace.digest_bank(C), detect.scan(ZH)))
        self.session(A, 'side-a', turn(BRIEF, '以后用英文回答'))
        self.session(B, 'side-b', turn(LONG))
        self.assertEqual(self.imported(apply=True), {'protected': 3})
        self.assertEqual(prefs.list_items(), [])
        self.assertTrue(prefs.finish('live', 'turn'))
        item, = prefs.list_items()
        self.assertEqual(item['stance'], 'zh')
        self.sync.assert_not_called()

    def test_paused_or_uninstalled_never_commits(self):
        self.session(A, 'sample', turn(BRIEF))
        self.ready.return_value = False
        with self.assertRaises(history.HistoryError):
            self.imported(apply=True)
        self.get.assert_not_called()
        self.open.assert_not_called()
        self.assertFalse(self.db.exists())
        self.ready.return_value = True
        prefs.set_enabled(False)
        before = self.db.read_bytes()
        for apply in (False, True):
            with self.assertRaises(history.HistoryError):
                self.imported(apply=apply)
        self.assertEqual(self.db.read_bytes(), before)
        self.open.assert_not_called()
        self.sync.assert_not_called()

    def test_malformed_or_duplicate_directory_pages_stop_before_reading_sessions(self):
        row = {'bank_id': A}
        for page in ({'banks': [row, row], 'total': 2}, {'banks': [], 'total': 2},
                     {'banks': [row], 'total': 1, 'offset': 1}, {'banks': [], 'total': False}):
            with self.subTest(page=page):
                self.get.side_effect = [page]
                with self.assertRaises(history.HistoryError):
                    self.imported(apply=True)
        self.open.assert_not_called()
        self.sync.assert_not_called()
        self.assertFalse(self.db.exists())

    def test_bad_evidence_rolls_back_prior_valid_rows_in_the_same_transaction(self):
        self.session(A, 'two-topics', turn(BRIEF, ZH))
        stats, evidence = history.collect(self.home)
        # response_language sorts before response_length, so one insert precedes the error.
        evidence[LABEL] = {'unhashed-project': detect.scan(BRIEF)[0]}
        with patch.object(history, 'collect', return_value=(stats, evidence)):
            with self.assertRaises(history.HistoryError):
                self.imported(apply=True)
        self.assertEqual(prefs.list_items(), [])
        self.assertEqual(prefs.pending_count(), 0)
        self.sync.assert_not_called()


if __name__ == '__main__':
    unittest.main()
