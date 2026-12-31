"""Synthetic source, independent SQLite replica and a loopback-only transport."""
from contextlib import closing
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import Mock

from memory_guard.preference_sync import PreferenceTarget, RetryableSyncError, sync_preferences
from memory_guard.privacy import PrivacyStore


class PreferenceSyncTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.source = self.home / 'source.sqlite3'
        self.store = self.enterContext(PrivacyStore(self.source, 'codex'))

    def test_M098_http_retry_rebuilds_snapshot_after_uncertain_commit(self):
        replica = self.home / 'replica.sqlite3'
        with closing(sqlite3.connect(replica)) as db, db:
            db.execute('CREATE TABLE copy(client, name, value, PRIMARY KEY(client,name))')
            db.execute("INSERT INTO copy VALUES('dsh','units','other-client')")

        self.store.manual('format', 'PRIVATE-LOCAL-98', local_only=True)
        self.store.manual('scoped', 'PRIVATE-SCOPED-98', context='example', local_only=True)
        self.store.manual('duplicate', 'includes PRIVATE-SCOPED-98')
        self.store.manual('PRIVATE-LOCAL-98-copy', 'alias')
        self.store.manual('layout', 'project-only', context='example')
        self.store.manual('theme', 'light')
        self.store.manual('summary', 'brief')
        self.store.manual('language', 'French', turn_id='remove-turn')
        self.store.observe('units', 'metric', project_id='sample', turn_id='u', original='Always use metric.',
                           verified=True, explicit=True, cross_project=True)
        captured = []

        class Receiver(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_PUT(self):
                body = self.rfile.read(int(self.headers['Content-Length']))
                captured.append((self.path, dict(self.headers), body))
                if self.path != '/codex/global':
                    self.send_error(404)
                    return
                with closing(sqlite3.connect(replica)) as dest, dest:
                    dest.execute("DELETE FROM copy WHERE client='codex'")
                    dest.executemany("INSERT INTO copy VALUES('codex',?,?)", json.loads(body).items())
                # The first commit succeeds but its acknowledgement is lost.
                self.send_response(503 if len(captured) == 1 else 204)
                self.end_headers()

        with HTTPServer(('127.0.0.1', 0), Receiver) as server:
            def put(snapshot):
                with closing(HTTPConnection(*server.server_address, timeout=5)) as conn:
                    conn.request('PUT', '/codex/global', json.dumps(snapshot).encode(),
                                 {'Content-Type': 'application/json'})
                    with conn.getresponse() as response:
                        response.read()
                        if response.status == 503:
                            with PrivacyStore(self.source, 'codex') as edit:
                                edit.withdraw('units')
                                edit.withdraw('scoped', context='example')
                                edit.block('remove-turn')
                                edit.manual('theme', 'PRIVATE-CHANGED-98', local_only=True)
                                edit.manual('summary', 'detailed')
                            raise RetryableSyncError('PRIVATE-ERROR-98')
                        return response.status == 204

            target = PreferenceTarget('codex', lambda: True, put)
            thread = Thread(target=server.serve_forever, args=(.02,), daemon=True)
            thread.start()
            try:
                with PrivacyStore(self.source, 'codex', readonly=True) as source:
                    report = sync_preferences(source, target)
            finally:
                server.shutdown()
                thread.join(timeout=5)
            self.assertFalse(thread.is_alive())

        self.assertEqual((report['status'], report['attempts']), ('synced', 2))
        self.assertEqual([json.loads(body) for _, _, body in captured], [
            dict(units='metric', theme='light', summary='brief', language='French'), dict(summary='detailed')])
        with closing(sqlite3.connect(replica.as_uri() + '?mode=ro', uri=True)) as dest:
            self.assertEqual(dest.execute('SELECT * FROM copy ORDER BY client').fetchall(),
                             [('codex', 'summary', 'detailed'), ('dsh', 'units', 'other-client')])
        self.assertEqual(self.store.preferences()['theme'], 'PRIVATE-CHANGED-98')
        self.assertIn('仅本机', report['local_only'])
        self.assertIn('推理', report['local_only'])
        self.assertIn('模型服务商可能看到', report['local_only'])
        self.assertNotIn('PRIVATE-', repr(captured))
        self.assertNotIn(b'PRIVATE-', replica.read_bytes())
        for marker in ('PRIVATE-', 'metric', 'detailed', 'summary', 'remove-turn'):
            self.assertNotIn(marker, json.dumps(report, ensure_ascii=False))

    def test_M098_empty_replacement_respects_withdrawal_and_local_override(self):
        self.store.manual('units', 'old-value')
        self.store.withdraw('units')
        # A manual edit alone does not remove the persistent sync exclusion.
        self.store.manual('units', 'new-value')
        self.store.observe('paper', 'A4', project_id='sample', turn_id='p', original='Always use A4.',
                           verified=True, explicit=True, cross_project=True)
        self.store.manual('paper', 'local-paper', local_only=True)
        sent = Mock(return_value=True)
        result = sync_preferences(self.store, PreferenceTarget('codex', lambda: True, sent))
        self.assertEqual(result['status'], 'synced')
        sent.assert_called_once_with({})

    def test_M098_permissions_rechecked_before_each_attempt(self):
        self.store.manual('units', 'metric')
        allowed = Mock(side_effect=[True, False])
        send = Mock(side_effect=TimeoutError('private-error'))
        denied = sync_preferences(self.store, PreferenceTarget('dsh', allowed, send))
        self.assertEqual((denied['status'], denied['attempts']), ('denied', 0))
        allowed.assert_not_called()
        send.assert_not_called()
        result = sync_preferences(self.store, PreferenceTarget('codex', allowed, send))
        self.assertEqual((result['status'], result['attempts']), ('denied', 1))
        self.assertIn('待核验', result['message'])
        send.assert_called_once_with({'units': 'metric'})
        self.assertEqual(allowed.call_count, 2)
        self.assertNotIn('private-error', repr(result))

    def test_M098_bounded_retry_receipt_and_source_failure(self):
        for callback, attempts in [(Mock(return_value=1), 1), (Mock(side_effect=ValueError('PRIVATE-98')), 1),
                                   (Mock(side_effect=ConnectionError('PRIVATE-98')), 3)]:
            result = sync_preferences(self.store, PreferenceTarget('codex', lambda: True, callback), retries=2)
            self.assertEqual((result['status'], callback.call_count), ('unverified', attempts))
            self.assertNotIn('PRIVATE-98', repr(result))
        with PrivacyStore(self.source, 'codex', readonly=True) as closed:
            pass
        sent = Mock()
        failure = sync_preferences(closed, PreferenceTarget('codex', lambda: True, sent))
        self.assertEqual(failure['status'], 'source_unavailable')
        sent.assert_not_called()
