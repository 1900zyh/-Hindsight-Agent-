"""Exercise the installer with isolated, synthetic assets. Never write into the real package."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import memory_dates as dates


class DateInstallTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.asset = dates.CHUNKS / dates.ASSET
        self.source = b'fixture'
        self.enterContext(patch.dict(dates.BASES, {dates.ASSET:dates.digest(self.source)}))
        self.render = self.enterContext(patch.object(dates, 'render', return_value=b'new code'))
        self.put(dates.PACKAGE/'package.json', b'{"version":"1.4.1"}')
        self.put(self.asset, self.source)
        self.refs = (dates.ASSET + ' ' + dates.ASSET).encode()
        for p in dates.MANIFESTS:
            self.put(p, self.refs)
        self.state = {'version':'1.4.1', 'scripts':{'other':{'file':'keep.js'}}}
        self.write_state()

    def put(self, rel, data):
        path = self.root/rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def write_state(self):
        self.put(dates.STATE, json.dumps(self.state).encode())

    def test_dry_run_and_repeat_install(self):
        edits = dates.plan(self.root)
        self.assertEqual(len(edits),4)
        self.assertEqual((self.root/dates.MANIFESTS[0]).read_bytes(), self.refs)
        dates.apply(self.root, edits)
        state = json.loads((self.root/dates.STATE).read_bytes())
        self.assertEqual(state['scripts']['other'], self.state['scripts']['other'])
        name = state['scripts'][dates.ASSET]['file']
        for p in dates.MANIFESTS:
            data = (self.root/p).read_bytes()
            self.assertEqual(data.count(name.encode()),2)
            self.assertEqual(len(data), len(self.refs))
        self.assertEqual(dates.plan(self.root),{})
        self.assertEqual((self.root/self.asset).read_bytes(), self.source)

    def test_translated_checksums_follow_references(self):
        self.state['zh_ui'] = {'outputs':{p.as_posix():dates.digest((self.root/p).read_bytes())
                                       for p in (*dates.MANIFESTS, self.asset)}}
        self.write_state()
        dates.apply(self.root, dates.plan(self.root))
        state = json.loads((self.root/dates.STATE).read_bytes())
        self.assertEqual(len(state['zh_ui']['outputs']),4)
        for name, sha in state['zh_ui']['outputs'].items():
            self.assertEqual(sha,dates.digest((self.root/name).read_bytes()))

    def test_unknown_build_or_manifest_aborts_before_writes(self):
        self.put(self.asset, b'not expected')
        with self.assertRaises(ValueError):
            dates.plan(self.root)
        self.render.assert_not_called()
        self.put(self.asset,self.source)
        self.put(dates.MANIFESTS[0],b'changed')
        with self.assertRaises(ValueError):
            dates.plan(self.root)
        self.assertEqual((self.root/dates.MANIFESTS[1]).read_bytes(),self.refs)

    def test_rollback_preserves_concurrent_changes(self):
        edits = dates.plan(self.root)
        self.put(dates.MANIFESTS[1],b'concurrent edit')
        with self.assertRaisesRegex(ValueError,'Concurrent change'):
            dates.apply(self.root, edits)
        self.assertEqual((self.root/dates.MANIFESTS[0]).read_bytes(), self.refs)
        self.assertEqual((self.root/dates.MANIFESTS[1]).read_bytes(), b'concurrent edit')
        self.assertEqual(json.loads((self.root/dates.STATE).read_bytes()),self.state)


if __name__ == '__main__':
    unittest.main()
