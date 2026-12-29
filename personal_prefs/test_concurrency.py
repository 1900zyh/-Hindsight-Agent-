"""36 synthetic queue submissions using six Windows worker processes."""
from concurrent.futures import ProcessPoolExecutor
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import learning, prefs


def _submit(args):
    path, index, at = args
    prefs.DB = Path(path)
    owner = 'abc'[index % 3] * 64
    session = 'synthetic-' + str(index)
    for _ in range(2):
        learning.enqueue(session, 'turn', owner, '我喜欢交付附上复现步骤。', at + index / 1000)
        learning.finish_turn(session, 'turn')
    return True


@unittest.skipUnless(os.name == 'nt', 'Windows DPAPI integration')
class ConcurrencyTests(unittest.TestCase):
    def test_36_submissions_and_replays_remain_transactional(self):
        original = prefs.DB
        try:
            with tempfile.TemporaryDirectory() as temporary:
                prefs.DB = Path(temporary) / 'concurrency.sqlite3'
                learning.configure(True)
                with ProcessPoolExecutor(max_workers=6) as executor:
                    results = list(executor.map(_submit, [(str(prefs.DB), i, time.time() - 60) for i in range(36)]))
                def extract(messages):
                    return [dict(source_id=m['id'], topic='delivery_reproduction_steps', scope='通用',
                        text='交付时附上复现步骤。', evidence=m['text'], explicit=False, action='upsert') for m in messages]
                processed = 0
                for _ in range(40):
                    count = learning.drain_once(extractor=extract,comparer=lambda rows,_:
                        [dict(id=r['id'],match='',relation='distinct') for r in rows])
                    processed += count
                    if not count:
                        break
                self.assertEqual((len(results), processed), (36, 36))
                self.assertEqual(learning.status()['counts'], {'done': 36})
                item, = prefs.list_items()
                self.assertEqual((item['status'], item['projects']), ('active', 3))
        finally:
            prefs.DB = original


if __name__ == '__main__':
    unittest.main()
