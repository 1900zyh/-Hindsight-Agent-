"""Offline outbox tests. Only temporary databases and mocked bank calls are used."""

from contextlib import closing, redirect_stderr, redirect_stdout
import io
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import syncer
else:
    import syncer


A, B = "a" * 32, "b" * 32


class SyncTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(folder) / "本地 #1.sqlite"
        self.db = self.enterContext(closing(sqlite3.connect(self.path, timeout=0, isolation_level=None)))
        self.db.executescript("""
            CREATE TABLE outbox(id TEXT PRIMARY KEY, revision TEXT NOT NULL, action TEXT NOT NULL,
                                scope TEXT NOT NULL, text TEXT NOT NULL);
            CREATE TABLE items(id TEXT PRIMARY KEY);
            INSERT INTO items VALUES ('preserve');
        """)
        self.http = self.enterContext(patch.object(syncer.bank.http.client, "HTTPConnection"))
        self.upsert = self.enterContext(patch.object(syncer.bank, "upsert", return_value=True))
        self.remove = self.enterContext(patch.object(syncer.bank, "remove", return_value=True))

    def tearDown(self):
        self.http.assert_not_called()
        self.assertEqual(self.db.execute("SELECT * FROM items").fetchall(), [("preserve",)])

    def queue(self, key=A, revision="1", action="upsert"):
        scope, text = ("", "") if action == "remove" else ("写作", "示例文本")
        self.db.execute("INSERT OR REPLACE INTO outbox VALUES (?,?,?,?,?)",
                        (key, revision, action, scope, text))

    def test_empty_outbox_never_calls_bank(self):
        self.assertEqual(syncer.sync(self.path), 0)
        self.upsert.assert_not_called()
        self.remove.assert_not_called()

    def test_confirmed_only_and_minimal_payload(self):
        self.queue()
        self.queue(B, action="remove")
        self.remove.return_value = False
        self.assertEqual(syncer.sync(self.path), 1)
        self.assertEqual(self.upsert.call_args.args, ({"id": A, "status": "active",
                                                      "scope": "写作", "text": "示例文本"},))
        self.assertEqual(self.remove.call_args.args, (B,))
        for call in (self.upsert, self.remove):
            self.assertEqual(call.call_args.kwargs["retries"], 0)
            self.assertGreater(call.call_args.kwargs["timeout"], 0)
            self.assertLessEqual(call.call_args.kwargs["timeout"], syncer._REQUEST_SECONDS)
        self.remove.return_value = True
        self.assertEqual(syncer.sync(self.path), 0)
        self.upsert.assert_called_once()
        self.assertEqual(self.remove.call_count, 2)

    def test_error_keeps_revision_without_logging_or_blocking_other_ids(self):
        self.queue()
        self.queue(B, action="remove")
        self.upsert.side_effect = syncer.bank.BankError("示例文本 " + str(self.path))
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            self.assertEqual(syncer.sync(self.path), 1)
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(self.db.execute("SELECT id, revision FROM outbox").fetchall(), [(A, "1")])
        self.upsert.side_effect = None
        self.assertEqual(syncer.sync(self.path), 0)
        self.remove.assert_called_once()

    def test_writer_can_replace_in_flight_revision_and_old_ack_cannot_clear_it(self):
        self.queue()

        def during_request(*args, **kwargs):
            self.queue(A, "2", "remove")  # Independent connection, zero lock wait.
            return True

        self.upsert.side_effect = during_request
        self.assertEqual(syncer.sync(self.path), 1)
        self.assertEqual(self.db.execute("SELECT revision, action FROM outbox").fetchone(), ("2", "remove"))
        self.assertEqual(syncer.sync(self.path), 0)
        self.remove.assert_called_once()

    def test_another_process_cannot_overtake_in_flight_request(self):
        self.queue()
        results = []
        probe = """
import sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
import syncer
with patch.object(syncer.bank.http.client, 'HTTPConnection') as http, \
        patch.object(syncer.bank, 'remove') as remove, patch.object(syncer.bank, 'upsert') as upsert:
    assert syncer.sync(Path(sys.argv[2])) == 1
    http.assert_not_called()
    remove.assert_not_called()
    upsert.assert_not_called()
"""

        def during_request(*args, **kwargs):
            self.queue(A, "2", "remove")
            args = [sys.executable, "-I", "-B", "-c", probe, str(Path(__file__).resolve().parent), str(self.path)]
            results.append(subprocess.run(args, capture_output=True, timeout=5).returncode)
            return True

        self.upsert.side_effect = during_request
        self.assertEqual(syncer.sync(self.path), 1)
        self.assertEqual(results, [0])
        self.assertEqual(syncer.sync(self.path), 0)
        self.remove.assert_called_once()

    def test_busy_writer_leaves_ack_pending(self):
        self.queue()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.assertEqual(syncer.sync(self.path), 1)
        finally:
            self.db.rollback()
        self.assertEqual(syncer.sync(self.path), 0)

    def test_expired_budget_stops_starting_requests(self):
        self.queue()
        self.queue(B)
        with patch.object(syncer.time, "monotonic", side_effect=[0, 0, syncer._BUDGET_SECONDS]):
            self.assertEqual(syncer.sync(self.path), 1)
        self.upsert.assert_called_once()
        self.assertEqual(syncer.sync(self.path), 0)

    def test_unknown_action_or_nonempty_delete_never_sent(self):
        self.queue(A, action="other")
        self.queue(B)
        self.db.execute("UPDATE outbox SET action='remove' WHERE id=?", (B,))
        self.assertEqual(syncer.sync(self.path), 2)
        self.upsert.assert_not_called()
        self.remove.assert_not_called()


if __name__ == "__main__":
    unittest.main()
