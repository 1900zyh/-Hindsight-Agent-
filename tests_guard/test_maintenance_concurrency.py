"""Cross-process single-request maintenance with disposable local callbacks."""
from dataclasses import replace
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import Mock

from memory_guard import Claim, Ledger, Scope
from memory_guard.maintenance import Maintenance
from memory_guard.pages import Pages


class MaintenanceConcurrencyTests(unittest.TestCase):
    def test_M084_expired_prepare_remains_exclusive_across_processes(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            now = root / 'clock'
            now.write_text('0', encoding='ascii')
            clock = lambda: float(now.read_text(encoding='ascii'))
            ledger = Ledger(root, Scope('codex', 'request-lock'), create=True, clock=clock)
            pages = Pages(ledger)
            claim = Claim('release', 'version')
            pages.register('status', [claim])
            ledger.record(claim, event_id='base', source='source', kind='world', value='1')
            ready, release = root / 'ready', root / 'release'
            child = '''
import sys
from pathlib import Path
from time import monotonic, sleep
sys.path.insert(0, sys.argv[1])
from memory_guard import Ledger, Scope
from memory_guard.maintenance import Maintenance
root = Path(sys.argv[2])
ledger = Ledger(root, Scope('codex', 'request-lock'),
                clock=lambda: float((root / 'clock').read_text(encoding='ascii')))
def prepare(draft, cap, key):
    (root / 'ready').write_text('ready', encoding='ascii')
    deadline = monotonic() + 10
    while not (root / 'release').exists():
        if monotonic() >= deadline:
            raise TimeoutError('test callback was not released')
        sleep(0.01)
    return draft, 3
def commit(draft, key):
    raise AssertionError('superseded preparation must not commit')
worker = Maintenance(ledger, daily_limit=100, per_refresh=10, lease=2)
print(worker.step(prepare=prepare, commit=commit), flush=True)
'''
            process = subprocess.Popen([sys.executable, '-I', '-S', '-B', '-c', child,
                                        str(Path(__file__).resolve().parents[1]), str(root)],
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                deadline = monotonic() + 5
                while not ready.exists() and process.poll() is None and monotonic() < deadline:
                    sleep(0.01)
                self.assertTrue(ready.exists(), 'child never entered preparation')
                now.write_text('3', encoding='ascii')
                # The independent request lock leaves the authority writable.
                ledger.record(claim, event_id='fix', source='errata', kind='user', action='correct',
                              value='2', expected=1)
                worker = Maintenance(ledger, daily_limit=100, per_refresh=10, lease=2)
                prepare = Mock(side_effect=lambda draft, cap, key: (draft, 4))
                commit = Mock(side_effect=lambda draft, key:
                              (replace(draft, refreshed='3'), replace(draft, refreshed='3')))
                self.assertEqual(worker.step(prepare=prepare, commit=commit), 'busy')
                prepare.assert_not_called()
                commit.assert_not_called()
                self.assertEqual(worker.usage(), dict(charged=10, requests=1, uncertain=1))
                self.assertEqual(pages.pending()[0]['rev'], 2)
                release.write_text('release', encoding='ascii')
                stdout, stderr = process.communicate(timeout=5)
                self.assertEqual(process.returncode, 0, stderr)
                self.assertEqual(stdout.strip(), 'superseded')
                self.assertEqual(worker.usage(), dict(charged=3, requests=1, uncertain=0))
                self.assertEqual(worker.step(prepare=prepare, commit=commit), 'verified')
                self.assertEqual(worker.usage(), dict(charged=7, requests=2, uncertain=0))
                self.assertTrue(pages.progress('fix')['pages_verified'])
                self.assertEqual(prepare.call_count, 1)
                self.assertEqual(commit.call_count, 1)
            finally:
                if process.poll() is None:
                    release.write_text('release', encoding='ascii')
                    try:
                        process.communicate(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.communicate(timeout=5)
