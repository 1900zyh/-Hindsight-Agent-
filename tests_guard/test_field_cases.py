"""Inventory and setup checks only. Never submit a field question."""
from collections import Counter
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unicodedata import normalize

from memory_guard.__main__ import dispatch
from memory_guard.ledger import encode
from tests_guard.field_cases import cases


def _key(text):
    return ''.join(normalize('NFKC', text).casefold().split())


class FieldInventory(unittest.TestCase):
    def test_inventory_and_serialization(self):
        rows = cases()
        self.assertEqual(json.loads(encode(rows)), rows)
        self.assertEqual(encode(rows), encode(cases()))
        self.assertEqual(Counter(c['kind'] for c in rows), dict(current=8, task=8, unknown=8))
        for kind in ('current', 'task', 'unknown'):
            self.assertEqual(Counter(c['client'] for c in rows if c['kind'] == kind), dict(codex=4, dsh=4))
        for k in ('id', 'project', 'source', 'semantic', 'query'):
            normalized = [_key(c[k]) for c in rows]
            self.assertTrue(all(normalized))
            self.assertEqual(len(set(normalized)), len(rows), k)
        self.assertEqual(len({re.sub(r'\d+', '#', _key(c['query'])) for c in rows}), len(rows))
        rows[0]['setup'][0].clear()
        self.assertTrue(cases()[0]['setup'][0])

    def test_keys_reference_declared_sources(self):
        for case in cases():
            self.assertEqual(set(case), set('id project client source semantic kind setup query expected '
                                            'forbidden evidence'.split()))
            self.assertIsInstance(case['forbidden'], list)
            self.assertTrue(all(isinstance(x, str) and x for x in case['forbidden']))
            self.assertIsInstance(case['evidence'], list)
            if case['kind'] == 'unknown':
                self.assertIsNone(case['expected'])
                self.assertEqual(case['evidence'], [])
            else:
                self.assertIsInstance(case['expected'], str)
                self.assertTrue(case['expected'].strip())
                self.assertNotIn(case['expected'], case['query'])
                self.assertFalse(any(s in case['expected'] for s in case['forbidden']))
                self.assertEqual(case['evidence'], [case['source']])
                ids = {cmd['source'] for cmd in case['setup'] if cmd['mode'] == 'ingest'}
                ids.update(s for cmd in case['setup'] if cmd['mode'] == 'checkpoint'
                           for s in cmd['changes']['evidence'])
                self.assertTrue(set(case['evidence']) <= ids)

    def test_declared_writes_and_revisions_in_empty_temporary_project(self):
        events = set()
        for case in cases():
            with self.subTest(case=case['id']), TemporaryDirectory() as home:
                self.assertEqual(case['setup'][0]['mode'], 'ingest')
                facts, checkpoints = 0, Counter()
                for command in case['setup']:
                    self.assertIn(command['mode'], {'ingest', 'checkpoint'})
                    self.assertFalse(set(command) & {'project', 'client', 'query', 'semantic', 'forbidden'})
                    self.assertNotIn(command['event_id'], events)
                    events.add(command['event_id'])
                    data = dict(command, project=case['project'], client=case['client'])
                    mode = data.pop('mode')
                    result = dispatch(mode, Path(home).resolve(), data)
                    if mode == 'ingest':
                        self.assertEqual(command['expected'], facts)
                        facts += 1
                        self.assertEqual(result['revision'], facts)
                    else:
                        task = command['task_id']
                        self.assertEqual(command['expected_revision'], checkpoints[task])
                        checkpoints[task] += 1
                        self.assertEqual(result['status'], 'saved')
                        self.assertEqual(result['revision'], checkpoints[task])
